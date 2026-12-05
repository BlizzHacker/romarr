import { once } from 'node:events';
import { appendFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { resolve } from 'node:path';
import { Readable } from 'node:stream';
import { pathToFileURL } from 'node:url';

const repository = 'TenchiMisaki/romarr';
const github = `https://api.github.com/repos/${repository}`;
const openrouter = 'https://openrouter.ai/api/v1';
const holdContext = 'openrabbit/openrouter-hold';
// PR #60 installed OpenRabbit. Its commit keeps the account-wide hold across pushes and PRs.
const holdCommit = 'd4380ebbdd2e58d9b8682932da93dcc3b70afad7';
const upstreamCooldownMs = 5 * 60_000;
const reviewMarker = '<!-- romarr-openrabbit-review:v1 -->\n';

function resetTime(value) {
  if (!/^\d{10}([0-9]{3})?$/.test(String(value ?? ''))) return 0;
  const epoch = Number(value);
  return epoch < 1e12 ? epoch * 1000 : epoch;
}

export function rateLimit(response, payload, now = Date.now()) {
  const error = payload?.error ?? payload?.choices?.[0]?.error;
  const metadata = error?.metadata;
  if (response.status !== 429 && error?.code !== 429 &&
      error?.type !== 'rate_limit_exceeded' && error?.code !== 'rate_limit_exceeded' &&
      metadata?.error_type !== 'rate_limit_exceeded') return null;

  const headers = Object.fromEntries(Object.entries(metadata?.headers ?? {}).map(
    ([name, value]) => [name.toLowerCase(), String(value)],
  ));
  const retryTimes = [response.headers.get('retry-after'), headers['retry-after']].map(value => {
    if (!value) return 0;
    return /^\d+$/.test(value) ? now + Number(value) * 1000 : Date.parse(value);
  });
  const next = Math.max(
    ...retryTimes.filter(Number.isFinite),
    resetTime(response.headers.get('x-ratelimit-reset')),
    resetTime(headers['x-ratelimit-reset']),
  );
  if (next > now && next < 1e14) return `until:${next}`;
  if (metadata?.limit_source === 'upstream_provider_shared_pool') {
    return `until:${now + upstreamCooldownMs}`;
  }
  return 'unknown';
}

export function holdReason(description, recovered, now = Date.now()) {
  if (description === undefined || description === 'cleared') return null;
  if (description === 'unknown') return recovered ? null : 'provider recovery must be confirmed';
  const until = /^until:(\d{13})$/.exec(description);
  if (!until) throw new Error('Unrecognized stored OpenRouter hold.');
  return Number(until[1]) > now ? `until ${new Date(Number(until[1])).toISOString()}` : null;
}

export async function run({ mode, env, fetch, review }) {
  const number = env.OPENRABBIT_PR;
  const head = env.OPENRABBIT_HEAD;
  const pullUrl = `${github}/pulls/${number}`;
  const reviewsUrl = `${pullUrl}/reviews`;
  if (env.GITHUB_REPOSITORY !== repository || !/^[1-9]\d*$/.test(number ?? '') ||
      !/^[a-f0-9]{40}$/.test(head ?? '') || !env.GITHUB_TOKEN) {
    throw new Error('Invalid OpenRabbit target or missing GitHub token.');
  }

  async function api(url, body) {
    const response = await fetch(url, {
      method: body ? 'POST' : 'GET',
      headers: {
        accept: 'application/vnd.github+json',
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        'content-type': 'application/json',
      },
      body: body ? JSON.stringify(body) : undefined,
      redirect: 'error',
      signal: AbortSignal.timeout(15_000),
    });
    if (!response.ok) throw new Error(`GitHub OpenRabbit state request failed (HTTP ${response.status}).`);
    return response;
  }

  async function isCurrent() {
    const pr = await (await api(pullUrl)).json();
    return pr.state === 'open' && pr.draft === false && pr.head?.sha === head &&
      pr.head.repo?.full_name === repository && pr.base?.repo?.full_name === repository &&
      pr.base.ref === 'main';
  }

  if (!await isCurrent()) return 'PR is closed, draft, out of scope, or superseded.';
  const recovered = env.GITHUB_EVENT_NAME === 'workflow_dispatch' &&
    env.GITHUB_REF === 'refs/heads/main' && env.OPENRABBIT_PROVIDER_RECOVERED === 'true';

  async function findInPages(url, select) {
    for (let page = 1; ; page += 1) {
      const response = await api(`${url}?per_page=100&page=${page}`);
      const match = (await response.json()).find(select);
      if (match || !response.headers.get('link')?.includes('rel="next"')) return match;
    }
  }

  const status = await findInPages(`${github}/commits/${holdCommit}/statuses`, entry =>
    entry.context === holdContext);
  const reason = holdReason(status?.description, recovered);
  if (reason) return `OpenRouter hold active: ${reason}.`;

  const existing = await findInPages(reviewsUrl, entry =>
    entry.commit_id === head && entry.state === 'COMMENTED' &&
    entry.user?.login === 'github-actions[bot]' && entry.body?.startsWith(reviewMarker));
  if (existing) return `OpenRabbit already reviewed ${head}.`;
  if (mode === 'check') return null;
  if (mode !== 'review' || !env.OPENROUTER_API_KEY) throw new Error('Missing OpenRouter API key.');

  async function saveHold(description) {
    await api(`${github}/statuses/${holdCommit}`, {
      state: 'success',
      context: holdContext,
      description,
      target_url: `https://github.com/${repository}/actions/runs/${env.GITHUB_RUN_ID}`,
    });
  }

  let hold;
  let persisted = false;
  let reviewUrl;
  let outdated = false;
  const originalFetch = globalThis.fetch;
  // OpenRabbit uses its own Undici fetch. Route that client through a loopback endpoint.
  const relay = createServer(async (request, reply) => {
    if (request.method !== 'POST' || request.url !== '/api/v1/chat/completions') {
      reply.writeHead(404).end();
      return;
    }
    try {
      if (hold) {
        reply.writeHead(429).end();
        return;
      }
      if (!await isCurrent()) {
        outdated = true;
        reply.writeHead(409).end();
        return;
      }
      // OpenRouter can send headers while the model is still generating the body.
      const started = performance.now();
      // Leave time to reply before OpenRabbit's 300-second Undici header timeout.
      const signal = AbortSignal.timeout(285_000);
      const response = await fetch(`${openrouter}/chat/completions`, {
        method: 'POST',
        headers: {
          authorization: `Bearer ${env.OPENROUTER_API_KEY}`,
          'content-type': 'application/json',
        },
        body: Readable.toWeb(request),
        duplex: 'half',
        redirect: 'error',
        signal,
      });
      const headersMs = Math.round(performance.now() - started);
      const payload = await response.clone().json().catch(() => undefined);
      hold = rateLimit(response, payload);
      if (hold) {
        const metadata = (payload?.error ?? payload?.choices?.[0]?.error)?.metadata;
        const source = [
          'openrouter_free_tier_daily',
          'openrouter_free_tier_per_minute',
          'upstream_provider_shared_pool',
        ].includes(metadata?.limit_source) ? metadata.limit_source : 'unclassified';
        console.warn(`OpenRouter rate limit (HTTP ${response.status}, source: ${source}).`);
        await saveHold(hold);
        persisted = true;
        reply.writeHead(429).end();
        return;
      }
      const body = await response.text().catch(error => {
        const elapsedMs = Math.round(performance.now() - started);
        const reason = signal.aborted ? 'relay deadline expired'
          : error?.cause?.code === 'UND_ERR_SOCKET' ? 'upstream socket closed'
            : 'body read failed';
        console.warn(`OpenRabbit body read failed (HTTP ${response.status}, ${reason}, headers ${headersMs}ms, total ${elapsedMs}ms).`);
        throw error;
      });
      const elapsedMs = Math.round(performance.now() - started);
      console.log(`OpenRabbit read the provider response (HTTP ${response.status}, headers ${headersMs}ms, total ${elapsedMs}ms).`);
      reply.writeHead(response.status, { 'content-type': 'application/json' }).end(body);
    } catch {
      reply.writeHead(502).end();
    }
  });
  relay.listen(0, '127.0.0.1');
  await once(relay, 'listening');
  const relayOrigin = `http://127.0.0.1:${relay.address().port}`;

  globalThis.fetch = async (input, init) => {
    const request = new Request(input, init);
    if (request.url.startsWith(`${relayOrigin}/`)) return originalFetch(input, init);
    if (request.url === reviewsUrl && request.method === 'POST') {
      const body = await request.clone().json();
      if (body.commit_id !== head || body.event !== 'COMMENT' || !await isCurrent()) {
        outdated = true;
        throw new Error('PR head changed before publishing the OpenRabbit review.');
      }
      const marked = new Request(request, { body: JSON.stringify({
        ...body, body: reviewMarker + body.body,
      }) });
      marked.headers.delete('content-length');
      const response = await fetch(marked);
      if (response.ok) reviewUrl = (await response.clone().json()).html_url;
      return response;
    }
    return fetch(input, init);
  };

  try {
    await review({
      owner: 'TenchiMisaki', repo: 'romarr', pullNumber: Number(number),
      githubToken: env.GITHUB_TOKEN, llmApiKey: 'loopback',
      llmProvider: 'openrouter', llmApiUrl: `${relayOrigin}/api/v1`, llmModel: 'openrouter/free',
      reviewMode: 'summary', toneMode: 'balanced', reviewLens: 'default',
    });
  } catch {
    if (!hold && !outdated) throw new Error('OpenRabbit review failed. No automatic retry.');
  } finally {
    globalThis.fetch = originalFetch;
    relay.close();
  }

  if (hold && !persisted) throw new Error('OpenRouter limited the review, but hold verification failed.');
  if (hold) return `OpenRouter hold recorded: ${holdReason(hold, false) ?? 'reset reached'}.`;
  if (outdated) return 'PR head changed during review.';
  if (!reviewUrl) throw new Error('No OpenRabbit review publication receipt.');
  if (status?.description === 'unknown') await saveHold('cleared');
  return `OpenRabbit reviewed ${head}: ${reviewUrl}`;
}

async function main() {
  const mode = process.argv[2];
  const result = await run({
    mode,
    env: process.env,
    fetch: globalThis.fetch,
    review: async context => {
      const { runReview } = await import(
        new URL('../../../.openrabbit-source/dist/reviewer.js', import.meta.url)
      );
      await runReview(context);
    },
  });
  if (result) console.log(result);
  if (mode === 'check') appendFileSync(process.env.GITHUB_OUTPUT, `eligible=${result === null}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
