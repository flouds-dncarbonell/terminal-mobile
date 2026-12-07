"""Authentication regression checks, without tmux or provider side effects."""
import time
import unittest
from unittest.mock import patch

from aiohttp import BasicAuth, CookieJar, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from mobile_server import APPLE_ICONS, PUBLIC_PWA_ASSETS, SESSION_AGE, SESSION_COOKIE, WEB, apple_icon, authenticated, session_signature


class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = web.Application(middlewares=[authenticated])
        self.app['credential'] = 'tester:test-password'

        async def page(request):
            return web.Response(text='OK')

        async def terminal(request):
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_str(request.query.get('window', ''))
            await socket.close()
            return socket

        self.app.router.add_get('/', page)
        self.app.router.add_post('/api/windows', page)
        self.app.router.add_get('/terminal/ws', terminal)
        for path in APPLE_ICONS:
            self.app.router.add_get(path, apple_icon)
        self.app.router.add_static('/assets/', WEB)
        self.app.router.add_get('/manifest.webmanifest', lambda r: web.FileResponse(WEB / 'manifest.webmanifest'))
        self.client = TestClient(TestServer(self.app), cookie_jar=CookieJar(unsafe=True))
        await self.client.start_server()
        self.origin = str(self.client.make_url('/')).rstrip('/')

    async def asyncTearDown(self):
        await self.client.close()

    async def login(self, **kwargs):
        return await self.client.get('/', auth=BasicAuth('tester', 'test-password'), **kwargs)

    async def test_login_sets_persistent_cookie(self):
        response = await self.login()
        self.assertEqual(response.status, 200)
        cookie = response.cookies[SESSION_COOKIE]
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Strict')
        self.assertEqual(cookie['path'], '/')
        self.assertEqual(int(cookie['max-age']), SESSION_AGE)
        self.assertEqual((await self.client.get('/')).status, 200)

    async def test_home_screen_assets_work_without_credentials_and_do_not_create_sessions(self):
        for path in PUBLIC_PWA_ASSETS:
            for method in ('GET', 'HEAD'):
                response = await self.client.request(method, path + '?v=1')
                self.assertEqual(response.status, 200, (method, path))
                self.assertNotIn(SESSION_COOKIE, response.cookies)
                if path.endswith('.png'):
                    self.assertEqual(response.content_type, 'image/png')
                    if method == 'GET':
                        self.assertTrue((await response.read()).startswith(b'\x89PNG\r\n\x1a\n'))
        # Fetching install assets must not grant access to the panel or scripts.
        for path in ('/', '/api/state', '/assets/app.js', '/assets/../mobile_server.py', '/terminal/ws'):
            self.assertEqual((await self.client.get(path)).status, 401, path)

    async def test_project_switch_websockets_need_only_cookie(self):
        await self.login()
        for window in ('$1', '$2', '$1', '$3'):
            async with self.client.ws_connect('/terminal/ws', params={'window': window}, origin=self.origin) as socket:
                self.assertEqual((await socket.receive()).data, window)
        response = await self.client.post('/api/windows', headers={'Origin': self.origin})
        self.assertEqual(response.status, 200)

    async def test_unauthenticated_and_wrong_password_rejected(self):
        for auth in (None, BasicAuth('tester', 'wrong')):
            response = await self.client.get('/', auth=auth)
            self.assertEqual(response.status, 401)
            self.assertIn('Basic realm=', response.headers['WWW-Authenticate'])
            self.assertNotIn(SESSION_COOKIE, response.cookies)

    async def test_invalid_expired_and_rotated_sessions_rejected(self):
        expires = str(int(time.time()) - 1)
        expired = f'{expires}.{session_signature(self.app["credential"], expires)}'
        future = str(int(time.time()) + SESSION_AGE * 2)
        too_far = f'{future}.{session_signature(self.app["credential"], future)}'
        for token in ('', 'invalid', '123.fake', '123.é', expired, too_far):
            response = await self.client.get('/', cookies={SESSION_COOKIE: token})
            self.assertEqual(response.status, 401)
        await self.login()
        with patch('mobile_server.time.time', return_value=time.time() + SESSION_AGE + 1):
            self.assertEqual((await self.client.get('/')).status, 401)
        # A password change invalidates the cookie, even before it expires.
        self.app['credential'] = 'tester:new-password'
        self.assertEqual((await self.client.get('/')).status, 401)

    async def test_cookie_does_not_bypass_origin_checks(self):
        await self.login()
        for headers in ({}, {'Origin': 'https://evil.example'}):
            response = await self.client.post('/api/windows', headers=headers)
            self.assertEqual(response.status, 403)
        with self.assertRaises(WSServerHandshakeError) as error:
            await self.client.ws_connect('/terminal/ws', origin='https://evil.example')
        self.assertEqual(error.exception.status, 403)

    async def test_secure_cookie_on_https_and_tailscale(self):
        # Mock the scheme seen by aiohttp; no dependency on local certificates.
        from aiohttp.test_utils import make_mocked_request
        from mobile_server import authenticated

        async def handler(request):
            return web.Response(text='OK')

        for url, host in (('https://localhost/', 'localhost'), ('http://panel.ts.net/', 'panel.ts.net')):
            request = make_mocked_request('GET', url, app=self.app, headers={
                'Host': host, 'Authorization': BasicAuth('tester', 'test-password').encode(),
            })
            if url.startswith('https:'):
                request = request.clone(scheme='https')
            response = await authenticated(request, handler)
            self.assertTrue(response.cookies[SESSION_COOKIE]['secure'])


if __name__ == '__main__':
    unittest.main()
