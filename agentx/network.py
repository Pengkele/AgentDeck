"""Advertise a host on local interfaces. Never expose a WAN or a port mapping."""

import asyncio
import ipaddress
import logging
import socket

import psutil
from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

PORT = 47261
SERVICE = "_agentx._tcp.local."
_OVERLAY = ipaddress.ip_network("100.64.0.0/10")
_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))) + (_OVERLAY,)


def private(ip):
    try:
        addr = ipaddress.IPv4Address(ip)
        return addr.is_loopback or any(addr in net for net in _NETWORKS)
    except ValueError:
        return False


def addresses() -> list[str]:
    result = []
    stats = psutil.net_if_stats()
    for name, items in psutil.net_if_addrs().items():
        if name in stats and not stats[name].isup:
            continue
        virtual = any(part in name.casefold() for part in ("vmware", "vethernet", "virtualbox", "wsl"))
        for item in items:
            if item.family != socket.AF_INET or not private(item.address):
                continue
            addr = ipaddress.IPv4Address(item.address)
            if not addr.is_loopback:
                result.append((0 if addr in _OVERLAY else (2 if virtual else 1), item.address))
    return list(dict.fromkeys(ip for _, ip in sorted(result)))[:8]


class Beacon:
    def __init__(self, device_id: str):
        self.device_id = device_id
        self.zc = None
        self.info = None

    async def publish(self, ips: list[str]):
        try:
            await self.close()
            if not ips:
                return
            self.zc = AsyncZeroconf(ip_version=IPVersion.V4Only, interfaces=ips)
            self.info = ServiceInfo(
                SERVICE, f"{self.device_id}.{SERVICE}", port=PORT,
                server=f"{self.device_id}.local.", parsed_addresses=ips
            )
            await self.zc.async_register_service(self.info)
        except Exception as exc:
            # DNS-SD is optional. An IP from the QR still works on unicast-only networks.
            logging.warning("Bonjour unavailable (%s)", type(exc).__name__)
            await self.close()

    async def close(self):
        if self.zc is not None:
            zc, info = self.zc, self.info
            self.zc = self.info = None
            try:
                async with asyncio.timeout(4):
                    if info:
                        await zc.async_unregister_service(info)
            except Exception:
                pass
            finally:
                await zc.async_close()
