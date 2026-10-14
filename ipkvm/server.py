import argparse
import asyncio
import faulthandler
import hashlib
import hmac
import json
import logging
import secrets
import signal
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web, WSMsgType
from .hid import HID
from .video import Video

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger(__name__)
COOKIE = 'ipkvm_session'


def same_origin(request):
    origin = request.headers.get('Origin')
    if not origin:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ('http', 'https') and parts.netloc.lower() == request.host.lower()


def verify_password(password, config):
    if not isinstance(password, str) or len(password) > 256:
        return False
    result = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(config['password_salt']), 310000)
    return hmac.compare_digest(result.hex(), config['password_hash'])


class Server:
    def __init__(self, config, video=None, hid=None):
        self.config = config
        self.video = video or Video(config.get('video_device', '/dev/video20'))
        self.hid = hid or HID()
        self.sessions = {}
        self.attempts = defaultdict(deque)
        self.sockets = set()
        self.app = web.Application(middlewares=[self.guard], client_max_size=4096)
        self.app.add_routes([
            web.get('/login', self.login_page), web.post('/api/login', self.login),
            web.post('/api/logout', self.logout), web.get('/', self.index),
            web.get('/assets/app.js', self.asset), web.get('/assets/style.css', self.asset),
            web.get('/assets/fullscreen.css', self.asset),
            web.get('/api/status', self.status), web.post('/api/video', self.configure),
            web.get('/snapshot.jpg', self.snapshot), web.get('/stream.mjpg', self.stream),
            web.get('/ws', self.websocket),
        ])
        self.app.on_startup.append(self.start)
        self.app.on_shutdown.append(self.shutdown)
        self.app.on_cleanup.append(self.cleanup)

    @web.middleware
    async def guard(self, request, handler):
        token = request.cookies.get(COOKIE, '')
        session = self.sessions.get(token)
        authenticated = bool(session and session > time.monotonic())
        request['authenticated'] = authenticated
        if request.method == 'POST' and not same_origin(request):
            raise web.HTTPForbidden(text='跨站请求被拒绝')
        public = request.path in ('/login', '/api/login', '/assets/style.css')
        if not public and not authenticated:
            if request.path == '/':
                raise web.HTTPFound('/login')
            raise web.HTTPUnauthorized(text='请先登录')
        response = await handler(request)
        if not response.prepared:
            response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                     'X-Frame-Options': 'DENY', 'Referrer-Policy': 'same-origin'})
        return response

    async def login_page(self, request):
        if request['authenticated']:
            raise web.HTTPFound('/')
        return web.FileResponse(ROOT / 'web/login.html')

    async def index(self, request):
        return web.FileResponse(ROOT / 'web/index.html')

    async def asset(self, request):
        return web.FileResponse(ROOT / 'web' / request.path.rsplit('/', 1)[-1])

    async def login(self, request):
        attempts = self.attempts[request.remote or 'unknown']
        now = time.monotonic()
        while attempts and attempts[0] < now - 300:
            attempts.popleft()
        if len(attempts) >= 8:
            raise web.HTTPTooManyRequests(text='登录尝试过多，请在 5 分钟后重试')
        attempts.append(now)
        try:
            data = await request.json()
            valid = data.get('username') == self.config['username'] and await asyncio.to_thread(
                verify_password, data.get('password'), self.config)
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            raise web.HTTPUnauthorized(text='用户名或密码错误')
        attempts.clear()
        token = secrets.token_urlsafe(32)
        self.sessions[token] = now + 43200
        response = web.json_response({'ok': True})
        response.set_cookie(COOKIE, token, httponly=True, samesite='Strict', secure=request.secure,
                            max_age=43200, path='/')
        return response

    async def logout(self, request):
        token = request.cookies.get(COOKIE, '')
        self.sessions.pop(token, None)
        for socket, session, owner in list(self.sockets):
            if session == token:
                await asyncio.to_thread(self.hid.release, owner)
                await socket.close()
        response = web.json_response({'ok': True})
        response.del_cookie(COOKIE, path='/')
        return response

    async def status(self, request):
        return web.json_response({'video': self.video.status(), 'hid': self.hid.status(),
                                  'username': self.config['username']})

    async def configure(self, request):
        try:
            data = await request.json()
            self.video.configure(data['width'], data['fps'], data['quality'])
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text='视频参数无效')
        return web.json_response({'ok': True})

    async def snapshot(self, request):
        _, jpeg = self.video.frame()
        if not jpeg:
            raise web.HTTPServiceUnavailable(text='暂无 HDMI 信号')
        return web.Response(body=jpeg, content_type='image/jpeg')

    async def stream(self, request):
        response = web.StreamResponse(headers={'Content-Type': 'multipart/x-mixed-replace; boundary=frame',
                                               'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})
        await response.prepare(request)
        with self.video.lock:
            self.video.clients += 1
        last = -1
        try:
            while self.sessions.get(request.cookies.get(COOKIE), 0) > time.monotonic():
                frame_id, jpeg = self.video.frame()
                if jpeg and frame_id != last:
                    last = frame_id
                    await asyncio.wait_for(response.write(
                        b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(jpeg)).encode() +
                        b'\r\n\r\n' + jpeg + b'\r\n'), timeout=3)
                await asyncio.sleep(0.008)
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            with self.video.lock:
                self.video.clients -= 1
        return response

    async def websocket(self, request):
        if not request.headers.get('Origin') or not same_origin(request):
            raise web.HTTPForbidden(text='WebSocket 来源无效')
        if len(self.sockets) >= 16:
            raise web.HTTPServiceUnavailable(text='连接数已满')
        socket = web.WebSocketResponse(heartbeat=10, max_msg_size=4096)
        await socket.prepare(request)
        owner, session = secrets.token_hex(16), request.cookies[COOKIE]
        entry = (socket, session, owner)
        self.sockets.add(entry)
        await socket.send_json({'type': 'state', 'hid': self.hid.status(owner)})
        count, reset_at = 0, time.monotonic() + 1
        try:
            async for message in socket:
                if self.sessions.get(session, 0) < time.monotonic():
                    break
                if message.type != WSMsgType.TEXT:
                    continue
                now = time.monotonic()
                if now >= reset_at:
                    count, reset_at = 0, now + 1
                count += 1
                if count > 200:
                    await socket.close(code=1008, message=b'Too many input messages')
                    break
                try:
                    data = json.loads(message.data)
                    if not isinstance(data, dict):
                        raise ValueError('无效消息')
                    kind = data.get('type')
                    if kind == 'acquire':
                        available = await asyncio.to_thread(self.hid.acquire, owner)
                        if not available:
                            await socket.send_json({'type': 'error', 'message': '已有其他浏览器正在控制'})
                        await socket.send_json({'type': 'state', 'hid': self.hid.status(owner)})
                    elif kind == 'release':
                        await asyncio.to_thread(self.hid.release, owner)
                        await socket.send_json({'type': 'state', 'hid': self.hid.status(owner)})
                    elif kind == 'heartbeat':
                        await asyncio.to_thread(self.hid.heartbeat, owner)
                        await socket.send_json({'type': 'state', 'hid': self.hid.status(owner)})
                    else:
                        await asyncio.to_thread(self.hid.action, owner, data)
                except (ValueError, TypeError, OSError, PermissionError) as exc:
                    await socket.send_json({'type': 'error', 'message': str(exc)})
        finally:
            self.sockets.discard(entry)
            await asyncio.to_thread(self.hid.release, owner)
        return socket

    async def watch(self):
        while True:
            await asyncio.to_thread(self.hid.watchdog)
            now = time.monotonic()
            for token, expires in list(self.sessions.items()):
                if expires < now:
                    self.sessions.pop(token, None)
            await asyncio.sleep(1)

    async def start(self, app):
        self.video.start()
        self.watch_task = asyncio.create_task(self.watch())

    async def shutdown(self, app):
        for socket, _, _ in list(self.sockets):
            await socket.close(code=1001, message=b'Service stopping')

    async def cleanup(self, app):
        self.watch_task.cancel()
        try:
            await self.watch_task
        except asyncio.CancelledError:
            pass
        await asyncio.to_thread(self.hid.close)
        await asyncio.to_thread(self.video.close)


def main():
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default='/etc/nanopc-ipkvm/config.json')
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    server = Server(config)
    web.run_app(server.app, host=config.get('host', '0.0.0.0'), port=config.get('port', 8090),
                access_log=None)


if __name__ == '__main__':
    main()
