"""Isolated browser regression: real touch swipes and local media, no tmux needed."""
import asyncio
import json
from pathlib import Path
import re
import tempfile
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
import project_files

BASE = Path(__file__).resolve().parent


async def swipe(page, dx=-180, dy=0, *, cancel=False, fingers=1):
    box = await page.locator('#file-content').bounding_box()
    x, y = box['x'] + box['width'] / 2 - dx / 2, box['y'] + 100
    session = await page.context.new_cdp_session(page)
    def points(x, y):
        return [{'x': x + i * 20, 'y': y, 'id': i} for i in range(fingers)]
    await session.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': points(x, y)})
    for step in range(1, 7):
        await session.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': points(x + dx * step / 6, y + dy * step / 6)})
    await session.send('Input.dispatchTouchEvent', {'type': 'touchCancel' if cancel else 'touchEnd', 'touchPoints': []})
    await session.detach()


async def main():
    with tempfile.TemporaryDirectory(prefix='terminal-swipe-') as temporary:
        root = Path(temporary)
        for name in ('01.svg', '02.svg', '03.svg'):
            (root / name).write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="1200"><rect width="1600" height="1200" fill="olive"/></svg>')
        (root / '00.txt').write_text('Not a media file')
        (root / '04.mov').write_bytes(b'unsupported codec')
        (root / 'folder').mkdir()
        html = (BASE / 'web/index.html').read_text()
        html = re.sub(r'<script src=.*?</script>', '', html)
        stub = '''<script>
          const $ = id => document.getElementById(id);
          const currentProject = () => ({path: PROJECT, name: 'Teste'});
          const api = async url => { const r = await fetch(url); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); };
          const terminal = {blur() {}};
          function setFontMenu() {} function updateInputState() {} function toast() {}
          document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => b.closest('dialog').close());
        </script><script src="/assets/files.js"></script>'''.replace('PROJECT', json.dumps(str(root)))
        html = html.replace('</body>', stub + '</body>')
        app = web.Application()
        async def index(request):
            return web.Response(text=html, content_type='text/html')
        app.router.add_get('/', index)
        app.router.add_static('/assets', BASE / 'web')
        project_files.register(app)
        with patch.object(project_files, 'project_root', return_value=root):
            async with TestServer(app) as server, async_playwright() as p:
                browser = await p.chromium.launch(args=['--no-sandbox'])
                for width in (390, 1280):
                    context = await browser.new_context(viewport={'width': width, 'height': 844}, has_touch=True, is_mobile=width < 500)
                    page = await context.new_page()
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    await page.goto(str(server.make_url('/')))
                    await page.locator('#files-toggle').click()
                    await page.locator('.file-row').filter(has_text='01.svg').click()
                    await expect(page.locator('#file-media-position')).to_have_text('1 / 4')
                    await expect(page.locator('#file-media-prev')).to_be_disabled()
                    await swipe(page)
                    await expect(page.locator('#file-name')).to_have_text('02.svg')
                    await expect(page.locator('#file-media')).not_to_have_class(re.compile('zoomed'))
                    await swipe(page, dx=180)
                    await expect(page.locator('#file-name')).to_have_text('01.svg')
                    await swipe(page, dx=180)  # No wrapping at the beginning.
                    await expect(page.locator('#file-name')).to_have_text('01.svg')
                    for kwargs in ({'dx': 20}, {'dx': 20, 'dy': 100}, {'cancel': True}, {'fingers': 2}):
                        await swipe(page, **kwargs)
                        await expect(page.locator('#file-name')).to_have_text('01.svg')
                    await page.wait_for_timeout(550)
                    await page.locator('#file-media img').tap()
                    await expect(page.locator('#file-media')).to_have_class('file-media zoomed')
                    await swipe(page)
                    await expect(page.locator('#file-name')).to_have_text('01.svg')
                    await page.locator('#file-media-next').click()
                    await expect(page.locator('#file-name')).to_have_text('02.svg')
                    await page.locator('#file-media-next').click()
                    await page.locator('#file-media-next').click()
                    await expect(page.locator('#file-name')).to_have_text('04.mov')
                    await expect(page.locator('#file-status')).to_contain_text('Use ↓ para baixar')
                    await expect(page.locator('#file-media-next')).to_be_disabled()
                    await swipe(page, dx=180)  # Can leave an unsupported media file.
                    await expect(page.locator('#file-name')).to_have_text('03.svg')
                    await page.locator('#file-back').click()
                    await page.locator('#files-filter').fill('02.svg')
                    await page.locator('.file-row').click()
                    await expect(page.locator('#file-media-nav')).to_be_hidden()
                    await swipe(page)
                    await expect(page.locator('#file-name')).to_have_text('02.svg')
                    await page.locator('#files-dialog [data-close]').click()
                    await expect(page.locator('#file-media img')).to_have_count(0)
                    assert not errors, errors
                    await context.close()
                await browser.close()
    print('media navigation ok (mobile and desktop)')


if __name__ == '__main__':
    asyncio.run(main())
