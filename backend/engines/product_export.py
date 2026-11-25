"""Portable XLSX product export with embedded images (no desktop Office needed)."""
import asyncio
from datetime import datetime
from io import BytesIO
import re
from urllib.parse import urljoin
from xml.sax.saxutils import escape

import aiohttp
from PIL import Image, ImageOps

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'
DRAW = 'http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing'
ART = 'http://schemas.openxmlformats.org/drawingml/2006/main'


def xml_text(value):
    return escape(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(value or ''))[:32767])


def local_time(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return str(value or '')


def normalize_image(payload):
    # Decode before embedding: CDN cards can be WebP/AVIF despite a JPEG URL.
    with Image.open(BytesIO(payload)) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError('商品图片尺寸过大')
        image = ImageOps.exif_transpose(image)
        image.thumbnail((1000, 1000))
        rgba = image.convert('RGBA')
        output = Image.new('RGB', rgba.size, 'white')
        output.paste(rgba, mask=rgba.getchannel('A'))
        buffer = BytesIO()
        output.save(buffer, format='JPEG', quality=90)
        return buffer.getvalue(), output.width, output.height


async def fetch_images(items, validate_url):
    """Download only approved product CDN URLs; validate every redirect too."""
    semaphore = asyncio.Semaphore(4)
    images = {}
    urls = list(dict.fromkeys(item.get('image_url') for item in items if item.get('image_url')))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                     headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://live.douyin.com/'}) as session:
        async def fetch(source):
            async with semaphore:
                for _ in range(2):
                    try:
                        url = source
                        for hop in range(4):
                            url = validate_url(url)
                            if not url:
                                return
                            async with session.get(url, allow_redirects=False) as response:
                                if response.status in (301, 302, 303, 307, 308):
                                    url = urljoin(url, response.headers.get('Location', ''))
                                    continue
                                response.raise_for_status()
                                payload = bytearray()
                                async for chunk in response.content.iter_chunked(65536):
                                    payload.extend(chunk)
                                    if len(payload) > 8 * 1024 * 1024:
                                        raise ValueError('商品图片文件过大')
                                images[source] = await asyncio.to_thread(normalize_image, bytes(payload))
                                return
                    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, Image.DecompressionBombError):
                        continue
        tasks = [asyncio.create_task(fetch(url)) for url in urls]
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks), timeout=60)
            except asyncio.TimeoutError:
                pass
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    return images


def product_xlsx(room, data, images, exported_at):
    """Embed images as cell values, never as floating drawing objects."""
    import xlsxwriter

    output = BytesIO()
    with xlsxwriter.Workbook(output, {'in_memory': True}) as workbook:
        sheet = workbook.add_worksheet('小黄车商品')
        header = workbook.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#20374F',
                                     'font_name': 'Microsoft YaHei', 'font_size': 11, 'valign': 'vcenter'})
        formats = [workbook.add_format({'font_name': 'Microsoft YaHei', 'font_size': 11,
                                       'font_color': '#253449', 'bg_color': color,
                                       'valign': 'vcenter', 'text_wrap': True})
                   for color in ('#FFFFFF', '#F1F5F9')]
        sheet.hide_gridlines(2)
        sheet.freeze_panes(1, 0)
        sheet.set_column('A:A', 20)
        sheet.set_column('B:B', 52)
        sheet.set_column('C:C', 16)
        sheet.set_column('D:D', 26)
        sheet.set_row(0, 28)
        sheet.write_row(0, 0, ['图片', '商品标题', '价格', '商品 ID'], header)
        for row, item in enumerate(data['items'], 1):
            style = formats[(row - 1) % 2]
            sheet.set_row(row, 100)
            picture = images.get(item.get('image_url'))
            if picture:
                sheet.embed_image(row, 0, 'product.jpg', {
                    'image_data': BytesIO(picture[0]), 'cell_format': style,
                    'description': item.get('name') or '商品图片'})
            else:
                sheet.write_string(row, 0, '图片下载失败' if item.get('image_url') else '未采集到图片', style)
            for column, field in enumerate(('name', 'price', 'product_id'), 1):
                value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(item.get(field) or ''))[:32767]
                sheet.write_string(row, column, value, style)
        sheet.autofilter(0, 0, len(data['items']), 3)
    return output.getvalue()
