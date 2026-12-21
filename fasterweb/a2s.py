"""Minimal Steam A2S_INFO query (server name, map, players) over UDP."""
import socket
import struct

_REQ = b"\xFF\xFF\xFF\xFFTSource Engine Query\x00"


def _cstr(data, i):
    end = data.index(b"\x00", i)
    return data[i:end].decode("utf-8", errors="replace"), end + 1


def query(host, port, timeout=1.0):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(_REQ, (host, port))
            data, _ = s.recvfrom(4096)
            if data[4:5] == b"A":  # challenge
                s.sendto(_REQ + data[5:9], (host, port))
                data, _ = s.recvfrom(4096)
        if data[4:5] != b"I":
            return None
        i = 6  # skip header + protocol byte
        name, i = _cstr(data, i)
        game_map, i = _cstr(data, i)
        folder, i = _cstr(data, i)
        game, i = _cstr(data, i)
        _appid = struct.unpack_from("<h", data, i)[0]
        i += 2
        players, max_players, bots = data[i], data[i + 1], data[i + 2]
        return {"name": name, "map": game_map, "game": game, "players": players,
                "max_players": max_players, "bots": bots}
    except (OSError, ValueError, IndexError, struct.error):
        return None
