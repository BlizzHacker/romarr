from __future__ import annotations
from contextlib import closing, contextmanager
from importlib.resources import files
from pathlib import Path
import base64, secrets, hashlib, http.client, json, os, ssl, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from romarr import host_companion, presets
from romarr.app import ROMarr, make_handler, Scheduler
from romarr.libraries import Game

root = Path.cwd()
if not (root / ".romarr-native-fixture").is_file():
    raise SystemExit("Run only in an explicit disposable scratch fixture")
fixture_secret = secrets.token_urlsafe(24)
login_secret = secrets.token_urlsafe(24)
data=(root/"div_write.gb").read_bytes()
assert hashlib.sha256(data).hexdigest()=="2be1e4da6fa24b9123d2a8bae47dd0d6f5e97e1855186c0c0f49e6d213eebfff"
hits=[]
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def do_GET(self):
  path=urlsplit(self.path).path; status=200; headers={}
  if self.headers.get("Authorization")!="Basic "+base64.b64encode(("fixture:"+fixture_secret).encode()).decode():
   self.send_response(401);self.send_header("WWW-Authenticate",'Basic realm="fixture"');self.send_header("Content-Length","0");self.end_headers();return
  hits.append(path)
  f=dict(id=456,rom_id=123,file_name="div_write.gb",full_path="roms/gb/div_write.gb",file_size_bytes=len(data))
  g=dict(id=123,name="Mooneye DIV write",platform_id=8,platform_fs_slug="gb",fs_name="div_write.gb",fs_size_bytes=len(data),has_file_on_disk=True,files=[f])
  if path=="/api/platforms": body=json.dumps([dict(id=8,slug="gb",fs_slug="gb",name="Game Boy")]).encode()
  elif path=="/api/roms": body=json.dumps(dict(items=[g],total=1)).encode()
  elif path=="/api/roms/123": body=json.dumps(g).encode()
  elif path=="/api/roms/456/files/content/div_write.gb":
   a,b=map(int,self.headers["Range"].removeprefix("bytes=").split("-"))
   assert 0<=a<=b<len(data); status=206;body=data[a:b+1]
   headers["ETag"]=chr(34)+hashlib.sha256(data).hexdigest()+chr(34); headers["Content-Range"]=f"bytes {a}-{b}/{len(data)}"
  else: status=404; body=b"{}"
  self.send_response(status);self.send_header("Content-Length",str(len(body)))
  self.send_header("Content-Type","application/octet-stream" if status==206 else "application/json")
  for k,v in headers.items():self.send_header(k,v)
  self.end_headers();self.wfile.write(body)

@contextmanager
def tls_server(handler):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(root / 'tls.pem', root / 'tls.key')
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(3)

client = ssl.create_default_context(cafile=str(root / 'tls.pem'))
native_lib = (root / 'native-out/libromm.so.1.1.0').resolve(strict=True)
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

resource = files('rom_hub').joinpath('host_companions', 'romm-on-demand.host-companion.json')
blob = resource.read_bytes()
expected_pin = '08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c'
assert hashlib.sha256(blob).hexdigest() == expected_pin
assert not host_companion._REVIEWED_PACKAGE_DIGESTS
# Process-local test fixture only: the exact production checkout stays unmodified.
Scheduler.start = lambda self: None
with tls_server(Handler) as romm_port, tempfile.TemporaryDirectory(prefix='fixture-data-', dir=root) as tmp:
    temp = Path(tmp)
    password = temp / 'password'
    with os.fdopen(os.open(password, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as f:
        f.write(fixture_secret + '\n')
    target = f'https://127.0.0.1:{romm_port}'
    settings = {'LIBRARY_ID':'fixture-romm','SERVER':target, 'USERNAME':'fixture',
                'PASSWORD_FILE':str(password), 'NATIVE_LIBRARY':str(native_lib), 'NATIVE_SHA256':sha(native_lib),
                'DIRECT_LOCAL':'1','ENABLED':'1'}
    env = {'ROMARR_DATA':str(temp/'state.json'), 'ROMARR_PASSWORD':login_secret,
           **{f'ROMARR_ON_DEMAND_{k}':v for k,v in settings.items()}}
    app = ROMarr(env)
    app.game_libraries = [({'id':'fixture-romm', 'type':'romm', 'url':target}, object())]
    app._library_cache = ([Game('123','MIT Mooneye DIV write',platform_slug='gb',library_id='fixture-romm')],0,'')
    presets.save_directories(app.runtime_manager().data_dir, {'discovered_emulators':{'sameboy':str(root/'mgba-wrapper')}})
    try:
        with tls_server(make_handler(app)) as port:
            origin = f'https://127.0.0.1:{port}'
            def request(method, route, body=None, cookie=None):
                h = {'Content-Type':'application/json','X-ROMarr-Request':'1'}
                if method == 'POST': h['Origin'] = origin
                if cookie: h['Cookie'] = cookie
                with closing(http.client.HTTPSConnection('127.0.0.1', port, context=client, timeout=10)) as conn:
                    conn.request(method, route, json.dumps(body) if body is not None else None, h)
                    response = conn.getresponse()
                    return response.status, json.loads(response.read()), response.getheader('Set-Cookie')

            status, _, set_cookie = request('POST','/api/v1/login',{'password':login_secret})
            assert status == 200 and '; Secure' in set_cookie
            cookie = set_cookie.split(';',1)[0]
            hub = '/api/v1/hub/host-companion'
            launch = '/api/v1/systems/romm-on-demand'
            selected = {'game_id':'123','library_id':'fixture-romm'}
            query = '?game_id=123&library_id=fixture-romm'
            assert request('GET',hub,cookie=cookie)[0] == 404
            assert request('POST',launch,selected,cookie)[0] == 404
            host_companion._REVIEWED_PACKAGE_DIGESTS = frozenset({expected_pin})
            host_companion.read_shipped_artifact = lambda: blob
            assert request('POST',hub,{'action':'install'},cookie)[1]['status'] == 'installed'
            assert request('POST',launch,selected,cookie)[0] == 404
            assert request('POST',hub,{'action':'enable'},cookie)[1]['status'] == 'enabled'
            assert request('GET',launch+query,cookie=cookie)[1]['state'] == 'idle'
            status, job, _ = request('POST',launch,selected,cookie)
            assert status == 202 and len(job['job_id']) == 32
            for _ in range(200):
                result = request('GET',launch+query+'&job_id='+job['job_id'],cookie=cookie)
                if result[1]['state'] != 'active':
                    break
                time.sleep(.1)
            assert result[0] == 200 and result[1]['state'] == 'finished', (result, hits)
            assert '/api/roms/456/files/content/div_write.gb' in hits
            staged = Path((root/'selected-path').read_text().strip())
            assert staged.is_relative_to(app.runtime_manager().data_dir)
            assert staged.name == 'game.gb' and not staged.exists()
            assert sha(root/'frame.raw') == '225d840117b1bec5148138824298f330967c5b73dd77f743298824dbd604a95c'
            print('TLS owner login -> install-only refusal -> enable -> authenticated launch -> RomM range -> real mGBA -> cleanup PASS')
            print((root/'playback-receipt').read_text().strip())
    finally:
        app.close()
