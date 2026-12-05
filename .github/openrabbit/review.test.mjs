import assert from 'node:assert/strict';
import test from 'node:test';
import { holdReason, rateLimit, run } from './review.mjs';

const now = Date.parse('2026-12-02T18:33:46Z');
const reset = Date.parse('2026-12-03T00:00:00Z');
const head = 'ddf6b383dc7c405c737cd37b33df5bd245def5df';
const repository = 'TenchiMisaki/romarr';
const reviewApiUrl = `https://api.github.com/repos/${repository}/pulls/77/reviews`;
const reviewUrl = `https://github.com/${repository}/pull/77#pullrequestreview-1`;
const marker = '<!-- romarr-openrabbit-review:v1 -->\n';
const context = 'openrabbit/openrouter-hold';

test('the recorded daily quota uses the millisecond epoch in provider metadata', () => {
  const body = { error: { code: 429, metadata: {
    headers: { 'X-RateLimit-Reset': String(reset) },
  } } };
  const hold = rateLimit(new Response(null, { status: 429 }), body, now);
  assert.equal(hold, `until:${reset}`);
  assert.match(holdReason(hold, true, reset - 1), /2026-12-03T00:00:00.000Z/);
  assert.equal(holdReason(hold, false, reset), null);
});

test('honor the later deadline and require confirmation if no reset is provided', () => {
  const response = new Response(null, {
    status: 429, headers: { 'Retry-After': '120', 'X-RateLimit-Reset': String((now + 60_000) / 1000) },
  });
  assert.equal(rateLimit(response, {}, now), `until:${now + 120_000}`);
  assert.equal(rateLimit(new Response(), { error: { type: 'rate_limit_exceeded' } }, now), 'unknown');
  assert.equal(rateLimit(new Response(), { choices: [{ error: { code: 429 } }] }, now), 'unknown');
  assert.equal(rateLimit(new Response(null, { status: 403 }), {}, now), null);
  assert.match(holdReason('unknown', false, now), /must be confirmed/);
  assert.equal(holdReason('unknown', true, now), null);
  assert.throws(() => holdReason('broken', false, now), /Unrecognized/);
});

function fixture() {
  const fork = { full_name: repository };
  const state = { hold: null, providerCalls: 0, published: [], wait: false, latest: head };
  const env = {
    GITHUB_REPOSITORY: repository, OPENRABBIT_PR: '77', OPENRABBIT_HEAD: head,
    GITHUB_RUN_ID: '1', GITHUB_TOKEN: 'fixture', OPENROUTER_API_KEY: 'fixture',
  };
  async function fetch(input, init) {
    const request = new Request(input, init);
    const { hostname, pathname } = new URL(request.url);
    if (hostname === 'openrouter.ai') {
      state.providerCalls += 1;
      if (state.rateLimitResponse) return state.rateLimitResponse;
      if (state.delayedBody) {
        return new Response(new ReadableStream({
          start(controller) {
            const complete = () => {
              request.signal.removeEventListener('abort', abort);
              controller.enqueue(new TextEncoder().encode('{"choices":[]}'));
              controller.close();
            };
            const abort = () => {
              clearTimeout(timer);
              controller.error(request.signal.reason);
            };
            const timer = setTimeout(complete, 120);
            request.signal.addEventListener('abort', abort, { once: true });
          },
        }), { headers: { 'Content-Type': 'application/json' } });
      }
      if (state.unreadableStatus) {
        return new Response(new ReadableStream({
          start(controller) {
            controller.error(new Error('Fixture: provider body read failed'));
          },
        }), { status: state.unreadableStatus, headers: { 'Retry-After': '120' } });
      }
      return state.wait ? Response.json({ error: { code: 429 } }, {
        status: 429, headers: { 'Retry-After': '120' },
      }) : Response.json({ choices: [] });
    }
    if (pathname.includes('/statuses/') && request.method === 'POST') {
      state.hold = await request.json();
      return Response.json(state.hold);
    }
    if (pathname.endsWith('/statuses')) {
      return Response.json(state.hold ? [state.hold] : []);
    }
    if (pathname.endsWith('/reviews')) {
      if (request.method === 'POST') {
        const review = await request.json();
        state.published.push({ ...review, state: 'COMMENTED', user: { login: 'github-actions[bot]' } });
        return Response.json({ html_url: reviewUrl });
      }
      return Response.json(state.published);
    }
    assert.match(pathname, /\/pulls\/\d+$/);
    return Response.json({
      state: 'open', draft: false,
      head: { sha: state.latest, repo: fork }, base: { ref: 'main', repo: fork },
    });
  }
  async function review({ llmApiUrl }) {
    const response = await globalThis.fetch(`${llmApiUrl}/chat/completions`, {
      method: 'POST', signal: AbortSignal.timeout(1500),
    });
    state.relayStatus = response.status;
    if (!response.ok) throw new Error('Review provider returned an error.');
    await globalThis.fetch(reviewApiUrl, {
      method: 'POST', body: JSON.stringify({ commit_id: head, event: 'COMMENT', body: 'Review' }),
    });
  }
  const invoke = (mode = 'review') => run({ mode, env, fetch, review });
  return { state, env, invoke };
}

test('one 429 creates a shared hold and later PRs never reach the provider', async () => {
  const { state, env, invoke } = fixture();
  state.wait = true;
  assert.match(await invoke(), /hold recorded/);
  assert.equal(state.hold.context, context);
  assert.match(state.hold.description, /^until:\d{13}$/);
  assert.equal(state.providerCalls, 1);
  env.OPENRABBIT_PR = '78';
  assert.match(await invoke('check'), /hold active/);
  assert.match(await invoke(), /hold active/);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
});

test('an expired hold allows one exact-head review and its receipt prevents duplicate calls', async () => {
  const { state, invoke } = fixture();
  state.hold = { context, description: `until:${Date.now() - 1}` };
  assert.equal(await invoke('check'), null);
  assert.equal(state.providerCalls, 0);
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.published[0].body, marker + 'Review');
  assert.equal(state.published[0].commit_id, head);
  assert.match(await invoke(), /already reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.published.length, 1);
});

test('a stale dispatch exits without contacting OpenRouter', async () => {
  const { state, invoke } = fixture();
  state.latest = 'a'.repeat(40);
  assert.match(await invoke(), /superseded/);
  assert.equal(state.providerCalls, 0);
});

test('an unreadable provider response returns a clean 502 without a retry or hold', async () => {
  const { state, invoke } = fixture();
  state.unreadableStatus = 200;
  await assert.rejects(invoke(), /OpenRabbit review failed. No automatic retry/);
  assert.equal(state.relayStatus, 502);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.hold, null);
  assert.deepEqual(state.published, []);
});

test('an unreadable 429 response still records the provider hold from headers', async () => {
  const { state, invoke } = fixture();
  state.unreadableStatus = 429;
  assert.match(await invoke(), /hold recorded/);
  assert.equal(state.hold.context, context);
  assert.match(state.hold.description, /^until:\d{13}$/);
  assert.equal(state.relayStatus, 429);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
});

test('a slow provider body can finish after the old relay deadline', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => {
    if (ms === 180_000) return timeout(30);
    if (ms === 285_000) return timeout(1000);
    return timeout(ms);
  });
  const { state, invoke } = fixture();
  state.delayedBody = true;
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.published.length, 1);
  assert.equal(state.hold, null);
});

test('an expired provider deadline fails cleanly without a retry or hold', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => timeout(ms === 285_000 ? 30 : ms));
  const { state, invoke } = fixture();
  state.delayedBody = true;
  await assert.rejects(invoke(), /OpenRabbit review failed. No automatic retry/);
  assert.equal(state.relayStatus, 502);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
  assert.equal(state.hold, null);
});

test('rate-limit diagnostics separate upstream capacity from account quota without logging provider text', async t => {
  const warn = t.mock.method(console, 'warn', () => {});
  const scenarios = [
    { source: 'upstream_provider_shared_pool', logged: 'upstream_provider_shared_pool', retryAfter: null },
    { source: 'openrouter_free_tier_per_minute', logged: 'openrouter_free_tier_per_minute', retryAfter: '120' },
    { source: 'openrouter_free_tier_daily', logged: 'openrouter_free_tier_daily', retryAfter: '120' },
    { source: 'unexpected sensitive provider text', logged: 'unclassified', retryAfter: null },
  ];
  for (const { source, logged, retryAfter } of scenarios) {
    const { state, invoke } = fixture();
    state.rateLimitResponse = Response.json({
      error: {
        code: 429,
        message: 'sensitive error body',
        metadata: { limit_source: source, raw: 'sensitive provider details' },
      },
    }, { status: 429, headers: retryAfter ? { 'Retry-After': retryAfter } : {} });
    assert.match(await invoke(), /hold recorded/);
    assert.equal(state.relayStatus, 429);
    assert.equal(state.providerCalls, 1);
    assert.deepEqual(state.published, []);
    if (retryAfter || source === 'upstream_provider_shared_pool') {
      assert.match(state.hold.description, /^until:\d{13}$/);
    }
    else assert.equal(state.hold.description, 'unknown');
    assert.match(await invoke('check'), /hold active/);
    assert.equal(state.providerCalls, 1);
    assert.deepEqual(warn.mock.calls.at(-1)?.arguments, [
      `OpenRouter rate limit (HTTP 429, source: ${logged}).`,
    ]);
  }
});

test('a confirmed upstream limit without reset gets a five-minute cooldown', () => {
  const body = { error: { code: 429, metadata: { limit_source: 'upstream_provider_shared_pool' } } };
  const response = new Response(null, { status: 429 });
  const ends = now + 300_000;
  const hold = rateLimit(response, body, now);
  assert.equal(hold, `until:${ends}`);
  assert.ok(holdReason(hold, false, ends - 1));
  assert.equal(holdReason(hold, false, ends), null);
  assert.equal(rateLimit(new Response(null, {
    status: 429, headers: { 'Retry-After': '600' },
  }), body, now), `until:${now + 600_000}`);
  assert.equal(rateLimit(response, {
    error: { code: 429, metadata: { limit_source: 'openrouter_free_tier_daily' } },
  }, now), 'unknown');
});
