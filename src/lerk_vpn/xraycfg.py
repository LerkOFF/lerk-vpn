"""Сборка конфигов Xray для каждого сервера и клиентских ссылок.

Модель: на сервере один вход VLESS + Reality (один порт, одна пара ключей). В нём живут
пользователи двух видов: клиенты (если сервер первый в цепочке) и звенья (если сервер идёт
после первого). Маршрут выбирается по email пользователя, поэтому через один сервер
могут проходить любые цепочки одновременно.
"""

from __future__ import annotations

import base64
import re
from urllib.parse import quote

from .model import Chain, Client, Node, Topology
from .state import State

FLOW = "xtls-rprx-vision"
INBOUND_TAG = "in"
API_TAG = "api"
API_PORT = 10085
RU_DOMAINS = ["domain:ru", "domain:su", "domain:xn--p1ai", "geosite:category-ru"]


def client_email(chain: str, client: str) -> str:
    return f"c.{chain}.{client}"


def hop_email(chain: str, index: int) -> str:
    return f"h.{chain}.{index}"


def outbound_tag(chain: str) -> str:
    return f"to.{chain}"


def chains_through(topo: Topology, node: str) -> list[Chain]:
    return [c for c in topo.chains.values() if node in c.path]


def users_at(topo: Topology, clients: list[Client], state: State, node: str) -> list[tuple[str, str, str]]:
    """Список (chain, email, uuid) для входа сервера."""
    users: list[tuple[str, str, str]] = []
    for chain in chains_through(topo, node):
        pos = chain.path.index(node)
        if pos == 0:
            for client in clients:
                if client.enabled and chain.name in client.chains:
                    users.append((chain.name, client_email(chain.name, client.name), state.client_uuid(client.name, chain.name)))
        else:
            users.append((chain.name, hop_email(chain.name, pos - 1), state.hop_uuid(chain.name, pos - 1)))
    return users


def build_node_config(topo: Topology, clients: list[Client], state: State, node_name: str) -> dict:
    node = topo.nodes[node_name]
    keys = state.node(node_name)
    through = chains_through(topo, node_name)
    users = users_at(topo, clients, state, node_name)
    is_exit = any(c.exit == node_name for c in through)

    inbound = {
        "tag": INBOUND_TAG,
        "listen": "0.0.0.0",
        "port": node.port,
        "protocol": "vless",
        "settings": {
            "clients": [{"id": uid, "flow": node.flow, "email": email} for _, email, uid in users],
            "decryption": "none",
        },
        "streamSettings": {
            "network": "tcp",
            "security": "reality",
            "realitySettings": {
                "show": False,
                "dest": f"{node.sni}:443",
                "xver": 0,
                "serverNames": [node.sni, *node.extra_sni],
                "privateKey": keys["private_key"],
                "shortIds": [keys["short_id"]],
            },
        },
    }
    if is_exit:
        inbound["sniffing"] = {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": True}

    outbounds: list[dict] = [{"tag": "block", "protocol": "blackhole"}]
    rules: list[dict] = []
    if is_exit:
        outbounds.append({"tag": "direct", "protocol": "freedom", "streamSettings": {"sockopt": {"domainStrategy": "UseIPv4"}}})
        rules.append({"type": "field", "inboundTag": [INBOUND_TAG], "ip": ["geoip:private"], "outboundTag": "block"})
        if node.block_torrents:
            rules.append({"type": "field", "inboundTag": [INBOUND_TAG], "protocol": ["bittorrent"], "outboundTag": "block"})

    if node.ru_direct:
        client_emails = [email for ch, email, _ in users if any(c.name == ch and c.path.index(node_name) == 0 for c in through)]
        if client_emails:
            # российские адреса и сайты клиенты входа получают напрямую с этого сервера, а не с выходного
            if not is_exit:
                outbounds.append({"tag": "direct", "protocol": "freedom", "streamSettings": {"sockopt": {"domainStrategy": "UseIPv4"}}})
            inbound["sniffing"] = {"enabled": True, "destOverride": ["http", "tls"], "routeOnly": True}
            rules.append({"type": "field", "inboundTag": [INBOUND_TAG], "user": client_emails, "domain": RU_DOMAINS, "outboundTag": "direct"})
            rules.append({"type": "field", "inboundTag": [INBOUND_TAG], "user": client_emails, "ip": ["geoip:ru"], "outboundTag": "direct"})

    for chain in through:
        pos = chain.path.index(node_name)
        emails = [email for ch, email, _ in users if ch == chain.name]
        if not emails:
            continue
        if pos == len(chain.path) - 1:
            target = "direct"
        else:
            target = outbound_tag(chain.name)
            nxt = topo.nodes[chain.path[pos + 1]]
            nxt_keys = state.node(nxt.name)
            out = (
                {
                    "tag": target,
                    "protocol": "vless",
                    "settings": {
                        "vnext": [
                            {
                                "address": nxt.host,
                                "port": nxt.port,
                                "users": [{"id": state.hop_uuid(chain.name, pos), "encryption": "none", "flow": nxt.flow}],
                            }
                        ]
                    },
                    "streamSettings": {
                        "network": "tcp",
                        "security": "reality",
                        "realitySettings": {
                            "serverName": nxt.sni,
                            "fingerprint": nxt.fingerprint,
                            "publicKey": nxt_keys["public_key"],
                            "shortId": nxt_keys["short_id"],
                            "spiderX": "/",
                        },
                    },
                }
            )
            if nxt.mux:
                out["mux"] = {"enabled": True, "concurrency": nxt.mux_concurrency}
            outbounds.append(out)
        rules.append({"type": "field", "inboundTag": [INBOUND_TAG], "user": emails, "outboundTag": target})

    # локальный API статистики: панель снимает трафик по клиентам, наружу порт не открыт
    api_inbound = {
        "tag": "api-in",
        "listen": "127.0.0.1",
        "port": API_PORT,
        "protocol": "dokodemo-door",
        "settings": {"address": "127.0.0.1"},
    }
    rules.insert(0, {"type": "field", "inboundTag": ["api-in"], "outboundTag": API_TAG})
    return {
        "log": {"loglevel": "warning"},
        "stats": {},
        "api": {"tag": API_TAG, "services": ["StatsService"]},
        "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True}}},
        "inbounds": [inbound, api_inbound],
        "outbounds": outbounds,
        "routing": {"domainStrategy": "AsIs", "rules": rules},
    }


COUNTRY_NAMES = {
    "AE": "ОАЭ", "AM": "Армения", "AT": "Австрия", "BG": "Болгария", "BY": "Беларусь", "CA": "Канада",
    "CH": "Швейцария", "CY": "Кипр", "CZ": "Чехия", "DE": "Германия", "DK": "Дания", "EE": "Эстония",
    "ES": "Испания", "FI": "Финляндия", "FR": "Франция", "GB": "Великобритания", "GE": "Грузия",
    "HK": "Гонконг", "HU": "Венгрия", "IE": "Ирландия", "IL": "Израиль", "IN": "Индия", "IT": "Италия",
    "JP": "Япония", "KG": "Киргизия", "KR": "Корея", "KZ": "Казахстан", "LT": "Литва", "LU": "Люксембург",
    "LV": "Латвия", "MD": "Молдова", "NL": "Нидерланды", "NO": "Норвегия", "PL": "Польша", "PT": "Португалия",
    "RO": "Румыния", "RS": "Сербия", "RU": "Россия", "SE": "Швеция", "SG": "Сингапур", "TR": "Турция",
    "UA": "Украина", "US": "США", "UZ": "Узбекистан",
}


def flag(country: str) -> str:
    """Эмодзи-флаг по коду страны (DE -> 🇩🇪). Happ рисует первый флаг в имени как иконку сервера."""
    cc = (country or "").upper()
    if not re.fullmatch(r"[A-Z]{2}", cc):
        return ""
    return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in cc)


def chain_label(topo: Topology, chain: Chain) -> tuple[str, str] | None:
    """Имя и подпись сервера для приложения: флаг и страна выхода, путь каскада.

    None, если у сервера выхода не указана страна: тогда в ссылке прежнее имя «цепочка-клиент».
    """
    out = topo.nodes[chain.exit]
    cc = out.country.upper()
    if not flag(cc):
        return None
    name = f"{flag(cc)} {COUNTRY_NAMES.get(cc, cc)}"
    # несколько серверов выхода в одной стране: Германия-1, Германия-2 по порядку в топологии
    same = list(dict.fromkeys(ch.exit for ch in topo.chains.values() if topo.nodes[ch.exit].country.upper() == cc))
    if len(same) > 1:
        name += f"-{same.index(out.name) + 1}"
    if len(chain.path) > 1:
        entry_cc = topo.nodes[chain.entry].country.upper() or chain.entry
        desc = f"Каскад {entry_cc} → {cc} · Reality"
    else:
        desc = "VLESS · Reality"
    return name, desc[:30]


def vless_link(topo: Topology, state: State, chain: Chain, client: str, label: tuple[str, str] | None = None) -> str:
    entry = topo.nodes[chain.entry]
    keys = state.node(entry.name)
    host = entry.public_host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    name, desc = label or (f"{chain.title}-{client}", "")
    remark = quote(name, safe="")
    if desc:
        # подпись под именем сервера в Happ вместо «VLESS / TCP / REALITY»
        remark += "?serverDescription=" + base64.b64encode(desc.encode()).decode()
    params = (
        f"encryption=none{'&flow=' + entry.flow if entry.flow else ''}&security=reality&sni={entry.sni}&fp={entry.fingerprint}"
        f"&pbk={keys['public_key']}&sid={keys['short_id']}&type=tcp&headerType=none"
    )
    return f"vless://{state.client_uuid(client, chain.name)}@{host}:{entry.port}?{params}#{remark}"


def client_links(topo: Topology, state: State, client: Client) -> list[str]:
    chains = [topo.chains[c] for c in client.chains if c in topo.chains]
    labels = [chain_label(topo, ch) for ch in chains]
    names = [lb[0] for lb in labels if lb]
    for i, (ch, lb) in enumerate(zip(chains, labels)):
        if lb and names.count(lb[0]) > 1:
            # две цепочки через один и тот же сервер выхода: различаем названием цепочки
            labels[i] = (f"{lb[0]} · {ch.title}", lb[1])
    return [vless_link(topo, state, ch, client.name, lb) for ch, lb in zip(chains, labels)]


def apply_order(topo: Topology) -> list[str]:
    """Сначала выходы и промежуточные звенья, потом входы: к моменту запуска входа цель уже слушает."""
    depth: dict[str, int] = {}
    for chain in topo.chains.values():
        for i, name in enumerate(chain.path):
            depth[name] = max(depth.get(name, 0), i)
    return sorted(topo.nodes, key=lambda n: (-depth.get(n, 0), n))
