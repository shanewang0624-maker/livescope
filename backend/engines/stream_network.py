"""Bounded DNS recovery and a loopback-only, authenticated CDN tunnel.

Only an approved CDN hostname (never a signed media URL) is sent to DoH.
The tunnel dials the verified numeric public address, preserving HTTP Host
and HTTPS SNI. It never changes machine DNS, proxy settings or hosts files.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import json
import secrets
import socket
import time
from urllib.parse import urlsplit

import aiohttp

CDN_DOMAINS = ('douyincdn.com', 'douyinliving.com', 'douyinvod.com', 'bytecdn.cn',
               'pstatp.com', 'ibytedtos.com', 'byteimg.com')
FAKE_NET = ipaddress.ip_network('198.18.0.0/15')
PROVIDERS = (('dns.alidns.com', '223.5.5.5', '/resolve'),
             ('dns.google', '8.8.8.8', '/resolve'))


class DNSRecoveryNeeded(ValueError):
    pass


def public_address(value):
    try:
        addr = ipaddress.ip_address(value.split('%', 1)[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return addr.is_global and not addr.is_multicast
    except ValueError:
        return False


def fake_address(value):
    try:
        addr = ipaddress.ip_address(value)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return addr in FAKE_NET
    except ValueError:
        return False


def approved_host(host):
    return bool(host) and any(host == d or host.endswith('.' + d) for d in CDN_DOMAINS)


def parse_dns_reply(data, host):
    if not isinstance(data, dict) or data.get('Status') != 0 or data.get('TC'):
        raise ValueError('Incomplete DNS reply')
    questions = data.get('Question', [])
    if isinstance(questions, dict):
        questions = [questions]  # AliDNS uses an object; Google uses an array.
    if (not isinstance(questions, list) or not questions or not isinstance(questions[0], dict)
            or questions[0].get('name', '').rstrip('.').lower() != host):
        raise ValueError('Mismatched DNS reply')
    answer = data.get('Answer', [])
    if not isinstance(answer, list) or not all(isinstance(r, dict) for r in answer):
        raise ValueError('Invalid DNS answer')
    records = [r for r in answer if r.get('type') in (1, 28)]
    ips = list(dict.fromkeys(r.get('data', '') for r in records))
    if not ips:
        return [], 1
    if not all(isinstance(ip, str) and public_address(ip) for ip in ips):
        raise ValueError('DNS reply is not public')
    ttl = max(1, min(60, *(int(r.get('TTL', 1)) for r in records)))
    return ips, ttl


class _Bootstrap(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        ip = next((ip for name, ip, _ in PROVIDERS if host == name), None)
        if not ip:
            raise OSError('Unknown DNS provider')
        return [dict(hostname=host, host=ip, port=port, family=socket.AF_INET,
                     proto=socket.IPPROTO_TCP, flags=socket.AI_NUMERICHOST)]

    async def close(self):
        pass


class PublicDNS:
    def __init__(self):
        self.cache = {}
        self.lock = asyncio.Lock()

    async def _query(self, host, provider):
        name, _, path = provider
        connector = aiohttp.TCPConnector(resolver=_Bootstrap(), use_dns_cache=False)
        async with aiohttp.ClientSession(connector=connector, trust_env=False,
                                       timeout=aiohttp.ClientTimeout(total=4)) as session:
            for kind in ('A', 'AAAA'):
                async with session.get(f'https://{name}{path}',
                                       params={'name': host, 'type': kind},
                                       allow_redirects=False) as response:
                    if response.status != 200:
                        raise ValueError('DNS provider failed')
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(8192):
                        raw.extend(chunk)
                        if len(raw) > 65536:
                            raise ValueError('Oversized DNS reply')
                    data = json.loads(raw)
                ips, ttl = parse_dns_reply(data, host)
                if ips:
                    return ips, ttl
        raise ValueError('No public DNS answer')

    async def resolve(self, host):
        if not approved_host(host):
            raise ValueError('直播流域名不在允许范围内。')
        async with self.lock:
            cached = self.cache.get(host)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            for provider in PROVIDERS:
                try:
                    async with asyncio.timeout(5):
                        ips, ttl = await self._query(host, provider)
                    # Validate again at this boundary, including provider adapters.
                    if not ips or not all(public_address(ip) for ip in ips):
                        raise ValueError('Non-public address')
                    if len(self.cache) >= 128:
                        self.cache.clear()
                    self.cache[host] = (time.monotonic() + ttl, ips)
                    return ips
                except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError, aiohttp.ClientError):
                    continue
        raise DNSRecoveryNeeded('直播流域名暂时无法解析，备用解析也未成功；稍后自动重试。若持续失败，请检查网络或代理的 DNS 设置。')


class StreamTunnel:
    """Short-lived HTTP/CONNECT proxy used only by this recording's FFmpeg."""
    def __init__(self):
        self.dns = PublicDNS()
        self.server = None
        self.tasks = set()
        self.token = secrets.token_hex(24)
        self.auth = 'Basic ' + base64.b64encode(('live:' + self.token).encode()).decode()
        self.error = None

    async def start(self, stream_url):
        await self.dns.resolve(urlsplit(stream_url).hostname)
        self.server = await asyncio.start_server(self._handle, '127.0.0.1', 0, limit=32768)
        port = self.server.sockets[0].getsockname()[1]
        return f'http://live:{self.token}@127.0.0.1:{port}'

    async def _dial(self, host, port):
        ips = await self.dns.resolve(host)
        for ip in ips[:4]:
            if not public_address(ip):
                raise ValueError('Not public')
            try:
                family = socket.AF_INET6 if ':' in ip else socket.AF_INET
                async with asyncio.timeout(3):
                    return await asyncio.open_connection(ip, port, family=family)
            except (OSError, asyncio.TimeoutError):
                continue
        # Avoid retaining an unreachable CDN edge until its TTL expires.
        self.dns.cache.pop(host, None)
        raise OSError('No reachable CDN address')

    @staticmethod
    async def _copy(reader, writer, idle_timeout=25):
        while True:
            data = await asyncio.wait_for(reader.read(65536), timeout=idle_timeout)
            if not data:
                return
            writer.write(data)
            await writer.drain()

    async def _handle(self, reader, writer):
        task = asyncio.current_task()
        if len(self.tasks) >= 16:
            writer.close()
            return
        self.tasks.add(task)
        upstream = None
        pumps = []
        try:
            raw = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), timeout=5)
            lines = raw.decode('iso-8859-1').split('\r\n')
            method, target, version = lines[0].split(' ')
            if method not in ('GET', 'HEAD', 'CONNECT') or version not in ('HTTP/1.0', 'HTTP/1.1'):
                raise ValueError('Unsupported proxy request')
            headers = {}
            for line in lines[1:]:
                if line:
                    key, value = line.split(':', 1)
                    key = key.lower()
                    if key in headers:
                        raise ValueError('Duplicate header')
                    headers[key] = value.strip()
            if not secrets.compare_digest(headers.get('proxy-authorization', ''), self.auth):
                writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="live-stream"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                await writer.drain()
                return
            if 'origin' in headers or 'transfer-encoding' in headers or headers.get('content-length', '0') != '0':
                raise ValueError('Unsupported request body')
            parsed = urlsplit('https://' + target if method == 'CONNECT' else target)
            host = (parsed.hostname or '').lower()
            port = parsed.port or (443 if parsed.scheme == 'https' else 80)
            if (not approved_host(host) or parsed.username or parsed.password or parsed.fragment
                    or '\\' in target or any(ord(c) < 33 for c in target)):
                raise ValueError('Unapproved destination')
            if method == 'CONNECT':
                if port != 443 or parsed.path or parsed.query:
                    raise ValueError('Unapproved tunnel')
            elif parsed.scheme != 'http' or port != 80:
                raise ValueError('Unapproved HTTP request')
            remote, upstream = await self._dial(host, port)
            if method == 'CONNECT':
                writer.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                await writer.drain()
                # A playback client may send nothing for hours after its GET.
                # Only lack of upstream media should time out the tunnel.
                pumps = [asyncio.create_task(self._copy(reader, upstream, None)),
                         asyncio.create_task(self._copy(remote, writer))]
                await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            else:
                path = parsed.path or '/'
                if parsed.query:
                    path += '?' + parsed.query
                # Never forward proxy credentials, a supplied Host, cookies or auth.
                safe = ''.join(f'{k}: {v}\r\n' for k, v in headers.items()
                               if k in ('range', 'user-agent', 'accept', 'referer', 'icy-metadata'))
                upstream.write(f'{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n{safe}\r\n'.encode('iso-8859-1'))
                await upstream.drain()
                await self._copy(remote, writer)
        except (OSError, ValueError, TypeError, UnicodeError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            self.error = '直播流备用连接暂时失败，已保留片段，稍后自动重试。'
            with contextlib.suppress(OSError):
                writer.write(b'HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                await writer.drain()
        finally:
            for pump in pumps:
                pump.cancel()
            if pumps:
                await asyncio.gather(*pumps, return_exceptions=True)
            if upstream:
                upstream.close()
            writer.close()
            self.tasks.discard(task)

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
