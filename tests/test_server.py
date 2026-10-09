import hashlib
import threading
import unittest

from aiohttp.test_utils import TestClient, TestServer
from ipkvm.server import Server
from tests.test_hid import MemoryHID


class MemoryVideo:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = 0
    def start(self): pass
    def close(self): pass
    def frame(self): return 1, b'jpeg'
    def status(self): return dict(signal=True)
    def configure(self, *args): pass


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        salt = bytes(16)
        config = dict(username='pi', password_salt=salt.hex(),
                      password_hash=hashlib.pbkdf2_hmac('sha256', b'test-password', salt, 310000).hex())
        self.hid = MemoryHID()
        self.server = Server(config, MemoryVideo(), self.hid)
        self.client = TestClient(TestServer(self.server.app))
        await self.client.start_server()
        self.origin = str(self.client.make_url('/')).rstrip('/')

    async def asyncTearDown(self):
        await self.client.close()

    async def login(self):
        response = await self.client.post('/api/login', json={'username': 'pi', 'password': 'test-password'})
        self.assertEqual(response.status, 200)
        self.assertIn('HttpOnly', response.headers['Set-Cookie'])

    async def test_authentication_and_origin(self):
        self.assertEqual((await self.client.get('/api/status')).status, 401)
        self.assertEqual((await self.client.post('/api/login', json={'username':'pi','password':'bad'})).status, 401)
        await self.login()
        self.assertEqual((await self.client.get('/api/status')).status, 200)
        self.assertEqual((await self.client.post('/api/video', json={}, headers={'Origin':'http://evil.invalid'})).status, 403)
        self.assertEqual((await self.client.get('/ws', headers={'Origin':'http://evil.invalid'})).status, 403)
        self.assertEqual((await self.client.post('/api/logout')).status, 200)
        self.assertEqual((await self.client.get('/snapshot.jpg')).status, 401)

    async def test_two_controllers_and_disconnect_release(self):
        await self.login()
        first = await self.client.ws_connect('/ws', headers={'Origin':self.origin})
        second = await self.client.ws_connect('/ws', headers={'Origin':self.origin})
        await first.receive_json(); await second.receive_json()
        await first.send_json({'type':'acquire'})
        self.assertTrue((await first.receive_json())['hid']['controlling'])
        await second.send_json({'type':'acquire'})
        self.assertEqual((await second.receive_json())['type'], 'error')
        self.assertFalse((await second.receive_json())['hid']['controlling'])
        await second.send_json({'type':'key','code':'KeyA','down':True})
        self.assertEqual((await second.receive_json())['type'], 'error')
        await first.send_json({'type':'key','code':'KeyA','down':True})
        await first.send_json({'type':'heartbeat'})
        await first.receive_json()
        self.assertIn('KeyA', self.hid.pressed)
        await first.send_json({'type':'release'})
        await first.receive_json()
        self.assertEqual(self.hid.pressed, set())
        await second.send_json({'type':'acquire'})
        self.assertTrue((await second.receive_json())['hid']['controlling'])
        await second.send_json({'type':'key','code':'KeyW','down':True})
        await second.send_json({'type':'heartbeat'})
        await second.receive_json()
        await second.close()
        # A heartbeat on the other socket waits for server processing after disconnect.
        import asyncio
        for _ in range(20):
            if self.hid.owner is None: break
            await asyncio.sleep(0.01)
        self.assertIsNone(self.hid.owner)
        self.assertEqual(self.hid.pressed, set())
        await first.close()


if __name__ == '__main__':
    unittest.main()
