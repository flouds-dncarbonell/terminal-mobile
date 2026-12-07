"""Browser regressions for suspended sockets, resume events and stalled handshakes.

Uses real WebSockets and the production frontend against an isolated server;
never opens or closes a tmux window or runs a shell command.
"""
import asyncio
from pathlib import Path

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

WEB = Path(__file__).resolve().parent / 'web'


async def main():
    connections = []
    inputs = []
    sockets = set()
    hold = False
    project = '/isolated/reconnect-test'

    async def state(request):
        return web.json_response({'projects': [{
            'path': project, 'name': 'Reconnect test', 'windows': [
                {'id': '@1', 'name': 'Shell', 'agent': 'shell'},
                {'id': '@2', 'name': 'Shell', 'agent': 'shell'},
            ],
        }], 'alerts': []})

    async def terminal(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.add(ws)
        identity = request.query['window']
        connections.append(identity)
        try:
            async for message in ws:
                if message.type != WSMsgType.BINARY:
                    continue
                if message.data.startswith(b'{'):
                    if not hold:
                        await ws.send_bytes(b'0\x1b[2J\x1b[HREADY ' + identity.encode())
                elif message.data.startswith(b'0'):
                    inputs.append((identity, message.data[1:]))
        finally:
            sockets.discard(ws)
        return ws

    async def shutdown(app):
        await asyncio.gather(*(ws.close() for ws in list(sockets)))

    app = web.Application()
    app.router.add_get('/', lambda r: web.FileResponse(WEB / 'index.html'))
    app.router.add_static('/assets/', WEB)
    app.router.add_get('/api/state', state)
    app.router.add_get('/api/quotas', lambda r: web.json_response({'accounts': [], 'providers': []}))
    app.router.add_get('/terminal/ws', terminal)
    app.on_shutdown.append(shutdown)

    async with TestServer(app) as server, async_playwright() as p:
        browser = await p.chromium.launch(args=['--no-sandbox'])
        context = await browser.new_context(
            viewport={'width': 820, 'height': 1180}, is_mobile=True,
            has_touch=True, service_workers='block',
        )
        await context.add_init_script('''
            window.testHidden = false;
            Object.defineProperty(document, 'hidden', {get: () => window.testHidden});
        ''')
        page = await context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            await page.goto(str(server.make_url('/')))
            await page.wait_for_function('terminalReady')
            assert connections == ['@1'], connections
            await page.locator('.tab').nth(1).click()
            await page.wait_for_function('terminalReady && selectedWindow === "@2"')

            # iOS can freeze the page without delivering the socket close event.
            await page.evaluate('''() => {
                window.testHidden = true;
                document.dispatchEvent(new Event('visibilitychange'));
            }''')
            assert await page.evaluate('terminalReady && socket.readyState === WebSocket.OPEN')
            before = len(connections)
            await page.evaluate('''() => {
                window.testHidden = false;
                document.dispatchEvent(new Event('visibilitychange'));
            }''')
            await page.wait_for_function('terminalReady && selectedWindow === "@2"')
            assert len(connections) == before + 1, connections
            assert connections[-1] == '@2'
            assert await page.evaluate('selectedProject') == project
            assert await page.evaluate('localStorage.getItem("window:" + selectedProject)') == '@2'
            print('OK: stale OPEN socket replaced on resume; project and selected tab preserved.')

            # Repeated lifecycle signals must not reconnect an already recovered socket.
            before = len(connections)
            await page.evaluate('''() => {
                document.dispatchEvent(new Event('visibilitychange'));
                window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
            }''')
            await page.wait_for_timeout(100)
            assert len(connections) == before, connections

            for events in [
                "window.dispatchEvent(new Event('offline')); window.dispatchEvent(new Event('online'));",
                "window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true})); window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));",
            ]:
                before = len(connections)
                await page.evaluate('() => {' + events + '}')
                await page.wait_for_function('terminalReady')
                assert len(connections) == before + 1, connections
                assert connections[-1] == '@2'
            print('OK: network recovery and back/forward cache restore reconnect without duplicate sockets.')

            # An open transport with no initial terminal screen must not get stuck.
            hold = True
            before = len(connections)
            await page.evaluate('''() => {
                window.dispatchEvent(new Event('offline'));
                window.dispatchEvent(new Event('online'));
            }''')
            await page.wait_for_function('connecting && !terminalReady && socket.readyState === WebSocket.OPEN')
            hold = False
            await page.wait_for_function('terminalReady', timeout=20000)
            assert len(connections) == before + 2, connections
            assert await page.evaluate('sendInput("RECONNECTED_INPUT")')
            for _ in range(100):
                if inputs:
                    break
                await asyncio.sleep(0.01)
            assert inputs == [('@2', b'RECONNECTED_INPUT')], inputs
            assert not errors, errors
            print('OK: stalled terminal handshake retried automatically; input delivered once to the same tab.')
        finally:
            await context.close()
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
