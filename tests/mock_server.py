"""Provedor Xtream de mentira, para testar sem usar uma conta real."""
import base64
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

b64 = lambda s: base64.b64encode(s.encode()).decode()
VIDEO = None
PORT = 0
REQUESTS = []


def api(q):
    if q.get("password") != "teste":
        return {"user_info": {"auth": 0}}
    action = q.get("action")
    if not action:
        return {"user_info": {"auth": 1, "status": "Active", "exp_date": "1830000000", "max_connections": "1"}}
    if action.endswith("categories"):
        return [{"category_id": str(i), "category_name": n} for i, n in enumerate(["Notícias", "Esportes", "Variedades", "Adultos +18", "Infantil"], 1)]
    if action == "get_live_streams":
        return [{"stream_id": i, "name": f"Canal {i} HD", "category_id": str(i % 3 + 1),
                 "stream_icon": f"http://127.0.0.1:{PORT}/logo.svg" if i % 2 else "",
                 "tv_archive": i % 2, "tv_archive_duration": "3"} for i in range(1, 2001)]
    if action == "get_vod_streams":
        return [{"stream_id": i, "name": f"Coração Valente {i}", "category_id": {0: "4", 1: "5"}.get(i % 50, str(i % 3 + 1)),
                 "rating": str(5 + i % 5), "stream_icon": f"http://127.0.0.1:{PORT}/logo.svg",
                 "container_extension": "mp4", "added": str(1700000000 + i)} for i in range(1, 60001)]
    if action == "get_series":
        return [{"series_id": i, "name": f"Série {i}", "category_id": "1", "last_modified": str(1700000000 + i),
                 "cover": f"http://127.0.0.1:{PORT}/logo.svg", "rating": "8"} for i in range(1, 50)]
    if action == "get_vod_info":
        return {"info": {"plot": "Uma sinopse de teste.", "genre": "Drama", "cast": "Fulano, Beltrana",
                         "backdrop_path": [f"http://127.0.0.1:{PORT}/logo.svg"], "youtube_trailer": "abcdefghijk"},
                "movie_data": {"container_extension": "mp4"}}
    if action == "get_series_info":
        return {"info": {"plot": "Série de teste."}, "episodes": {str(s): [
            {"id": str(s * 100 + e), "episode_num": e, "season": s, "title": f"Episódio {e}",
             "container_extension": "mp4", "info": []} for e in range(1, 6)] for s in (1, 2)}}
    if action == "get_simple_data_table":
        now = int(time.time()) // 3600 * 3600
        return {"epg_listings": [{"title": b64(f"Programa {i}"), "description": b64("Descrição"),
                "start": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now + i * 3600)),
                "start_timestamp": str(now + i * 3600), "stop_timestamp": str(now + (i + 1) * 3600),
                "has_archive": int(i < 0)} for i in range(-3, 6)]}
    return []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlsplit(self.path)
        REQUESTS.append(u.path)
        if u.path == "/player_api.php":
            body, kind = json.dumps(api({k: v[0] for k, v in parse_qs(u.query).items()})).encode(), "application/json"
        elif u.path == "/logo.svg":
            body, kind = (Path(__file__).parent.parent / "sintonia" / "sintonia.svg").read_bytes(), "image/svg+xml"
        elif VIDEO and u.path.split("/")[1] in ("live", "movie", "series", "timeshift"):
            body, kind = VIDEO, "video/mp4"
        else:
            self.send_error(404)
            return
        start, end = 0, len(body) - 1
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start, end = int(a or 0), int(b) if b else end
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", kind)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
        self.end_headers()
        try:
            if u.path.startswith("/live/"):  # canal ao vivo chega no ritmo da transmissão
                self.wfile.write(body[start:start + 1_000_000])
                for at in range(start + 1_000_000, end + 1, 50_000):
                    self.wfile.write(body[at:min(at + 50_000, end + 1)])
                    time.sleep(0.12)
            else:
                self.wfile.write(body[start:end + 1])
        except OSError:
            pass


def serve(port=0, video=None):
    global VIDEO, PORT
    VIDEO = Path(video).read_bytes() if video else None
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    PORT = server.server_port
    return server


if __name__ == "__main__":
    server = serve(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
    server.serve_forever()
