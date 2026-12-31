import os
import time
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import requests


class DownloadTask:
    def __init__(self, url, save_dir, num_threads, on_update):
        self.url = url
        self.save_dir = save_dir
        self.num_threads = num_threads
        self.on_update = on_update

        parsed = urllib.parse.urlparse(url)
        filename = os.path.basename(parsed.path)
        self.filename = urllib.parse.unquote(filename) if filename else f"file_{int(time.time())}.bin"
        self.filepath = os.path.join(save_dir, self.filename)

        self.total_size = 0
        self.downloaded = 0
        self.status = "Menyiapkan..."
        self.speed = 0.0
        self.supports_range = False

        self.paused = threading.Event()
        self.paused.set()
        self.cancelled = False
        self.lock = threading.Lock()

    def format_size(self, size_bytes):
        if size_bytes <= 0:
            return "0 B"
        units = ["B", "KB", "MB", "GB", "TB"]
        i = 0
        while size_bytes >= 1024 and i < len(units) - 1:
            size_bytes /= 1024.0
            i += 1
        return f"{size_bytes:.2f} {units[i]}"

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            head = requests.head(self.url, allow_redirects=True, timeout=15)
            self.total_size = int(head.headers.get("Content-Length", 0))
            self.supports_range = head.headers.get("Accept-Ranges", "").lower() == "bytes"
        except Exception:
            self.total_size = 0
            self.supports_range = False

        if self.total_size > 0:
            with open(self.filepath, "wb") as f:
                f.truncate(self.total_size)

        self.status = "Mengunduh"
        self.on_update(self)
        threading.Thread(target=self._speed_monitor, daemon=True).start()

        try:
            if self.supports_range and self.total_size > 524288 and self.num_threads > 1:
                self._multi_thread_download()
            else:
                self._single_thread_download()

            if self.cancelled:
                self.status = "Dibatalkan"
                if os.path.exists(self.filepath):
                    os.remove(self.filepath)
            else:
                self.status = "Selesai"
                self.speed = 0
        except Exception as e:
            self.status = f"Gagal: {str(e)[:20]}"
            self.speed = 0

        self.on_update(self)

    def _speed_monitor(self):
        last_bytes = 0
        while self.status in ["Mengunduh", "Dijeda"] and not self.cancelled:
            time.sleep(1)
            if self.status == "Dijeda":
                self.speed = 0
                last_bytes = self.downloaded
            else:
                current = self.downloaded
                self.speed = current - last_bytes
                last_bytes = current
            self.on_update(self)

    def _download_chunk(self, start, end):
        headers = {"Range": f"bytes={start}-{end}"}
        with requests.get(self.url, headers=headers, stream=True, timeout=20) as r:
            r.raise_for_status()
            with open(self.filepath, "r+b") as f:
                f.seek(start)
                for chunk in r.iter_content(chunk_size=16384):
                    if self.cancelled:
                        return
                    self.paused.wait()
                    if chunk:
                        f.write(chunk)
                        with self.lock:
                            self.downloaded += len(chunk)

    def _multi_thread_download(self):
        part_size = self.total_size // self.num_threads
        ranges = []
        for i in range(self.num_threads):
            start = i * part_size
            end = self.total_size - 1 if i == self.num_threads - 1 else (start + part_size - 1)
            ranges.append((start, end))

        with ThreadPoolExecutor(max_workers=self.num_threads) as executor:
            futures = [executor.submit(self._download_chunk, s, e) for s, e in ranges]
            for f in futures:
                f.result()

    def _single_thread_download(self):
        with requests.get(self.url, stream=True, timeout=20) as r:
            r.raise_for_status()
            if self.total_size == 0:
                self.total_size = int(r.headers.get("Content-Length", 0))
            with open(self.filepath, "wb") as f:
                for chunk in r.iter_content(chunk_size=16384):
                    if self.cancelled:
                        return
                    self.paused.wait()
                    if chunk:
                        f.write(chunk)
                        with self.lock:
                            self.downloaded += len(chunk)

    def toggle_pause(self):
        if self.status == "Mengunduh":
            self.paused.clear()
            self.status = "Dijeda"
        elif self.status == "Dijeda":
            self.paused.set()
            self.status = "Mengunduh"
        self.on_update(self)

    def cancel(self):
        self.cancelled = True
        self.paused.set()
