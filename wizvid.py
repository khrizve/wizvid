import sys
import re
import json
import time
import yt_dlp
import os
import shutil
import zipfile
import tarfile
import urllib.request
import glob
from urllib.parse import urlparse, quote
import subprocess
import platform
import tempfile
import threading
import hashlib
import struct
import zlib

from yt_dlp.utils import DownloadCancelled

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QTextEdit,
    QPushButton, QFileDialog, QProgressBar, QComboBox, QLineEdit, QFrame, QScrollArea,
    QStackedWidget, QSpinBox, QMessageBox, QSystemTrayIcon, QMenu, QAbstractButton,
    QToolButton, QDialog, QListWidget, QListWidgetItem, QSizePolicy,
)
from PyQt6.QtCore import (
    Qt, QUrl, QThread, pyqtSignal, QObject, QSettings, QVariantAnimation,
    QEasingCurve, QRectF, QPointF, QByteArray, QSize, QTimer, QEvent,
)
from PyQt6.QtGui import (
    QPixmap, QDesktopServices, QPainter, QPainterPath, QColor, QBrush, QIcon,
    QPen, QLinearGradient, QImage,
)
from PyQt6.QtSvg import QSvgRenderer


class DownloadCancelledException(DownloadCancelled):
    """Must subclass yt-dlp's DownloadCancelled so yt-dlp re-raises it even
    when 'ignoreerrors' is enabled (i.e. for playlist downloads)."""


TERMINAL_STATUSES = frozenset({'Completed', 'Failed', 'Cancelled'})


# ---------------------------------------------------------------------------
# yt-dlp version checker / auto-updater
# ---------------------------------------------------------------------------

def _ytdlp_system_vendor_dir():
    """Directory the .deb package bundles yt-dlp into."""
    return '/usr/share/wizvid/vendor'


def _ytdlp_user_vendor_dir():
    """User-writable yt-dlp location; the launcher prefers it when present."""
    return os.path.join(os.path.expanduser('~'), '.local', 'share', 'wizvid', 'vendor')


def _ytdlp_is_vendored():
    """True when the loaded yt-dlp came from the system or user vendor directory."""
    ytdlp_path = os.path.abspath(yt_dlp.__file__)
    return any(
        ytdlp_path.startswith(os.path.abspath(d) + os.sep)
        for d in (_ytdlp_system_vendor_dir(), _ytdlp_user_vendor_dir())
    )


def _parse_ytdlp_version(version_str):
    """Parse a yt-dlp version string (e.g. '2026.08.19' or '2026.8.19')
    into a comparable tuple with leading zeros normalized."""
    parts = []
    for token in re.split(r'[.\-_]+', str(version_str).strip()):
        if not token:
            continue
        if token.isdigit():
            parts.append((0, int(token), ''))
        else:
            m = re.match(r'^([a-zA-Z]+)(\d+)$', token)
            if m:
                parts.append((1, int(m.group(2)), m.group(1).lower()))
            else:
                parts.append((1, 0, token.lower()))
    return tuple(parts)


class YtDlpUpdateWorker(QObject):
    """Checks PyPI for the latest yt-dlp version and upgrades if needed."""
    status = pyqtSignal(str)
    update_found = pyqtSignal(str, str)
    up_to_date = pyqtSignal(str)
    update_done = pyqtSignal(str)
    update_failed = pyqtSignal(str)

    def run(self):
        try:
            current_version = yt_dlp.version.__version__
            self.status.emit(f"Checking yt-dlp version (installed: {current_version}) ...")

            req = urllib.request.Request(
                "https://pypi.org/pypi/yt-dlp/json",
                headers={"User-Agent": "WizVid"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read()

            latest_version = json.loads(data)["info"]["version"]

            if _parse_ytdlp_version(latest_version) <= _parse_ytdlp_version(current_version):
                self.status.emit(f"yt-dlp is up to date ({current_version})")
                self.up_to_date.emit(current_version)
                return

            self.status.emit(
                f"New yt-dlp version available: {latest_version} "
                f"(installed: {current_version}). Updating ..."
            )
            self.update_found.emit(current_version, latest_version)

            if getattr(sys, 'frozen', False):
                err = "In-app yt-dlp updates are not supported in standalone frozen builds."
                self.status.emit(f"yt-dlp update failed: {err}")
                self.update_failed.emit(err)
                return

            if _ytdlp_is_vendored():
                # /usr/share is not writable and the system python is PEP 668
                # managed, so install into the user vendor dir instead. The
                # launcher puts that dir on PYTHONPATH ahead of the bundled copy.
                target = _ytdlp_user_vendor_dir()
                parent = os.path.dirname(target)
                os.makedirs(parent, exist_ok=True)
                staging = tempfile.mkdtemp(prefix='vendor.new.', dir=parent)
                backup = os.path.join(parent, f'vendor.old.{os.getpid()}')
                self.status.emit(f"Installing yt-dlp {latest_version} into {target} ...")
                try:
                    cmd = [sys.executable, "-m", "pip", "install", "--quiet",
                           "--upgrade", "--target", staging, "--no-deps",
                           f"yt-dlp=={latest_version}"]
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                    if result.returncode != 0 or not os.path.isdir(os.path.join(staging, 'yt_dlp')):
                        err = result.stderr.strip() or result.stdout.strip() or "pip install did not produce yt_dlp package"
                        self.status.emit(f"yt-dlp update failed: {err}")
                        self.update_failed.emit(err)
                        return

                    shutil.rmtree(backup, ignore_errors=True)
                    moved_old = False
                    if os.path.exists(target):
                        os.replace(target, backup)
                        moved_old = True
                    try:
                        os.replace(staging, target)
                    except Exception:
                        if moved_old and os.path.exists(backup) and not os.path.exists(target):
                            os.replace(backup, target)
                        raise
                    finally:
                        shutil.rmtree(backup, ignore_errors=True)
                finally:
                    if os.path.exists(staging):
                        shutil.rmtree(staging, ignore_errors=True)

                self.status.emit(f"yt-dlp updated to {latest_version} successfully!")
                self.update_done.emit(latest_version)
                return

            cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                self.status.emit(f"yt-dlp updated to {latest_version} successfully!")
                self.update_done.emit(latest_version)
            else:
                err = result.stderr.strip() or result.stdout.strip()
                self.status.emit(f"yt-dlp update failed: {err}")
                self.update_failed.emit(err)

        except Exception as exc:
            self.status.emit(f"Could not check yt-dlp version: {exc}")
            self.update_failed.emit(str(exc))


# ---------------------------------------------------------------------------
# FFmpeg helpers
# ---------------------------------------------------------------------------

def _ffmpeg_bin_name():
    return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


def _local_ffmpeg_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg_bin")


def _find_system_ffmpeg():
    return shutil.which("ffmpeg")


def _get_ffmpeg_download_url():
    machine = platform.machine().lower()
    if sys.platform == "win32":
        url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        return url, "zip"
    else:
        arch = "amd64" if ("x86_64" in machine or "amd64" in machine) else "arm64"
        url = f"https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-{arch}-static.tar.xz"
        return url, "tar"


def _download_ffmpeg_to_local(status_callback=None):
    local_dir = _local_ffmpeg_dir()
    os.makedirs(local_dir, exist_ok=True)

    url, archive_type = _get_ffmpeg_download_url()
    archive_path = os.path.join(local_dir, "ffmpeg_archive" + (".zip" if archive_type == "zip" else ".tar.xz"))

    def _report(msg):
        if status_callback:
            status_callback(msg)

    _report(f"Downloading ffmpeg from {url} ...")

    try:
        def _reporthook(count, block_size, total_size):
            if total_size > 0 and count % 200 == 0:
                pct = min(100, int(count * block_size * 100 / total_size))
                _report(f"Downloading ffmpeg ... {pct}%")

        urllib.request.urlretrieve(url, archive_path, reporthook=_reporthook)
    except Exception as exc:
        _report(f"Failed to download ffmpeg: {exc}")
        return None

    _report("Extracting ffmpeg ...")

    try:
        if archive_type == "zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(local_dir)
        else:
            with tarfile.open(archive_path, "r:xz") as tf:
                tf.extractall(local_dir)
    except Exception as exc:
        _report(f"Failed to extract ffmpeg: {exc}")
        return None

    bin_name = _ffmpeg_bin_name()
    for root, _dirs, files in os.walk(local_dir):
        if bin_name in files:
            ffmpeg_exe = os.path.join(root, bin_name)
            if sys.platform != "win32":
                os.chmod(ffmpeg_exe, 0o755)
            _report(f"ffmpeg installed at: {ffmpeg_exe}")
            try:
                os.remove(archive_path)
            except OSError:
                pass
            return ffmpeg_exe

    _report("Could not locate ffmpeg binary after extraction.")
    return None


def ensure_ffmpeg(status_callback=None):
    def _report(msg):
        if status_callback:
            status_callback(msg)

    sys_ffmpeg = _find_system_ffmpeg()
    if sys_ffmpeg:
        _report(f"System ffmpeg found: {sys_ffmpeg}")
        return sys_ffmpeg

    local_dir = _local_ffmpeg_dir()
    bin_name = _ffmpeg_bin_name()
    for root, _dirs, files in os.walk(local_dir):
        if bin_name in files:
            local_ffmpeg = os.path.join(root, bin_name)
            _report(f"Local ffmpeg found: {local_ffmpeg}")
            return local_ffmpeg

    _report("ffmpeg not found - downloading automatically ...")
    return _download_ffmpeg_to_local(status_callback=status_callback)


class FfmpegSetupWorker(QObject):
    finished = pyqtSignal(str)
    status = pyqtSignal(str)

    def run(self):
        path = ensure_ffmpeg(status_callback=self.status.emit)
        self.finished.emit(path or "")


# ---------------------------------------------------------------------------
# Download worker (runs one URL/playlist download in a background thread)
# ---------------------------------------------------------------------------

THUMBS_CACHE_DIR = os.path.join(
    os.path.expanduser('~'), '.local', 'share', 'wizvid', 'thumbs')


def _extract_thumbnail_url(info):
    """Pick the best thumbnail URL from a yt-dlp video or playlist info dict."""
    if not isinstance(info, dict):
        return ''
    url = info.get('thumbnail') or ''
    if not url and info.get('thumbnails'):
        for item in reversed(info['thumbnails']):
            if isinstance(item, dict) and item.get('url'):
                url = item['url']
                break
    if not url and isinstance(info.get('entries'), list) and info['entries']:
        first = info['entries'][0] or {}
        url = _extract_thumbnail_url(first)
    return url


def _fetch_thumbnail_bytes(url, timeout=8):
    """Fetch raw thumbnail image bytes without raising."""
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception:
        return None


def _file_uri(filepath):
    """Convert a local path to a file:// URI matching GLib/GIO encoding."""
    return 'file://' + quote(os.path.abspath(filepath), safe="/:@!$&'()*+,;=-._~")


def _extract_embedded_cover_bytes(filepath):
    """Extract embedded cover art bytes from an MP3/MP4/M4A via ffprobe+ffmpeg."""
    if not filepath or not os.path.isfile(filepath):
        return None
    ffprobe_cmd = shutil.which('ffprobe') or 'ffprobe'
    ffmpeg_cmd = shutil.which('ffmpeg') or 'ffmpeg'
    chosen_idx = None
    try:
        probe = subprocess.run(
            [ffprobe_cmd, '-v', 'error', '-select_streams', 'v',
             '-show_entries', 'stream=index,codec_name:stream_disposition=attached_pic',
             '-of', 'csv=p=0', filepath],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10)
        if probe.returncode == 0 and probe.stdout.strip():
            streams = []
            for line in probe.stdout.strip().splitlines():
                parts = [p.strip() for p in line.split(',')]
                if len(parts) >= 3:
                    streams.append((parts[0], parts[1].lower(), parts[2] == '1'))
            # 1) Prefer explicit attached_pic stream
            for idx, _codec, is_pic in streams:
                if is_pic:
                    chosen_idx = idx
                    break
            # 2) Otherwise prefer an embedded still image stream (mjpeg/png)
            if chosen_idx is None:
                for idx, codec, _is_pic in streams:
                    if codec in ('mjpeg', 'png', 'webp'):
                        chosen_idx = idx
                        break
    except Exception:
        pass
    if chosen_idx is None:
        return None
    try:
        proc = subprocess.run(
            [ffmpeg_cmd, '-v', 'error', '-i', filepath,
             '-map', f'0:{chosen_idx}', '-frames:v', '1',
             '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass
    return None


def _png_inject_text_chunks(png_bytes, kv_pairs):
    """Inject uncompressed PNG tEXt chunks right after IHDR (Qt uses zTXt for long
    strings, which GLib/GNOME Files ignores when validating Thumb::URI)."""
    sig = b'\x89PNG\r\n\x1a\n'
    if not png_bytes.startswith(sig):
        return png_bytes
    ihdr_len = struct.unpack('>I', png_bytes[8:12])[0]
    insert_at = 8 + 4 + 4 + ihdr_len + 4
    chunks = []
    for key, val in kv_pairs:
        payload = key.encode('latin-1') + b'\x00' + str(val).encode('latin-1', errors='replace')
        crc = zlib.crc32(b'tEXt' + payload) & 0xffffffff
        chunks.append(struct.pack('>I4s', len(payload), b'tEXt') + payload + struct.pack('>I', crc))
    return png_bytes[:insert_at] + b''.join(chunks) + png_bytes[insert_at:]


def _write_freedesktop_thumbnail(filepath, thumb_bytes=None):
    """Write standard Freedesktop thumbnails (~/.cache/thumbnails/) so Linux
    file managers (GNOME Files/Nautilus, Dolphin, Thunar, Nemo) immediately
    display the real cover thumbnail for both MP3 and MP4 files."""
    if not sys.platform.startswith('linux'):
        return False
    if not filepath or not os.path.isfile(filepath):
        return False
    try:
        st = os.stat(filepath)
        uri = _file_uri(filepath)
        md5_hex = hashlib.md5(uri.encode('utf-8')).hexdigest()
        cache_root = os.path.join(os.path.expanduser('~'), '.cache', 'thumbnails')

        # Clear any stale GNOME failure cache (caused by thumbnailing mid-download)
        for fail_file in glob.glob(os.path.join(cache_root, 'fail', '*', f'{md5_hex}.png')):
            try:
                os.remove(fail_file)
            except OSError:
                pass

        img = QImage.fromData(thumb_bytes) if thumb_bytes else QImage()
        if img.isNull():
            extracted = _extract_embedded_cover_bytes(filepath)
            if extracted:
                img = QImage.fromData(extracted)
        if img.isNull():
            return False

        meta = [
            ('Thumb::URI', uri),
            ('Thumb::MTime', str(int(st.st_mtime))),
            ('Thumb::Size', str(st.st_size)),
        ]
        wrote_any = False
        for bucket, max_dim in (('large', 256), ('x-large', 512)):
            bucket_dir = os.path.join(cache_root, bucket)
            os.makedirs(bucket_dir, exist_ok=True)
            scaled = img.scaled(
                max_dim, max_dim,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            dst = os.path.join(bucket_dir, f'{md5_hex}.png')
            tmp = f'{dst}.{os.getpid()}.tmp.png'
            if scaled.save(tmp, 'PNG'):
                with open(tmp, 'rb') as rf:
                    raw = rf.read()
                patched = _png_inject_text_chunks(raw, meta)
                with open(tmp, 'wb') as wf:
                    wf.write(patched)
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, dst)
                wrote_any = True
        return wrote_any
    except Exception:
        return False


def _save_playlist_folder_cover(data, playlist_dir):
    """Save folder.jpg inside a playlist folder and set GNOME custom-icon."""
    if not data or not playlist_dir:
        return ''
    try:
        img = QImage.fromData(data)
        if img.isNull():
            return ''
        os.makedirs(playlist_dir, exist_ok=True)
        out = os.path.join(playlist_dir, 'folder.jpg')
        if img.save(out, 'JPG', 90):
            if sys.platform.startswith('linux') and shutil.which('gio'):
                try:
                    subprocess.run(
                        ['gio', 'set', playlist_dir, 'metadata::custom-icon', _file_uri(out)],
                        check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=5)
                except Exception:
                    pass
            return out
    except Exception:
        pass
    return ''


def _save_cached_thumb(pixmap):
    """Save a compact 112x112 cover-cropped JPEG for History rows."""
    if pixmap is None or pixmap.isNull():
        return ''
    try:
        os.makedirs(THUMBS_CACHE_DIR, exist_ok=True)
        img = pixmap.toImage() if isinstance(pixmap, QPixmap) else pixmap
        if img.isNull():
            return ''
        scaled = img.scaled(
            112, 112,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        x = max(0, (scaled.width() - 112) // 2)
        y = max(0, (scaled.height() - 112) // 2)
        cropped = scaled.copy(x, y, 112, 112)
        digest = hashlib.sha1(f'{time.time_ns()}-{os.getpid()}'.encode('utf-8')).hexdigest()[:16]
        out = os.path.join(THUMBS_CACHE_DIR, f'{digest}.jpg')
        if cropped.save(out, 'JPG', 85):
            return out
    except Exception:
        pass
    return ''


def _cleanup_cached_thumb(path):
    """Delete a cached History thumbnail safely (only inside THUMBS_CACHE_DIR)."""
    if not path:
        return
    try:
        abs_p = os.path.abspath(path)
        abs_dir = os.path.abspath(THUMBS_CACHE_DIR)
        if os.path.commonpath([abs_p, abs_dir]) == abs_dir and os.path.isfile(abs_p):
            os.remove(abs_p)
    except Exception:
        pass


class DownloadWorker(QObject):
    progress_signal = pyqtSignal(dict)
    phase_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool)
    error_signal = pyqtSignal(str)
    playlist_name_signal = pyqtSignal(str)
    thumbnail_signal = pyqtSignal(bytes)
    title_signal = pyqtSignal(str)
    paused_signal = pyqtSignal()
    resumed_signal = pyqtSignal()
    cancelled_signal = pyqtSignal()

    def __init__(self, urls, options):
        super().__init__()
        self.urls = urls
        self.options = options
        self.is_playlist = False
        self._playlist_title = ''
        self._last_vid_id = None
        self._last_thumb_bytes = None
        self._thumb_lock = threading.Lock()
        self._is_paused = False
        self._is_cancelled = False
        self.ydl_instance = None

    def _store_thumb_bytes(self, data):
        if data:
            with self._thumb_lock:
                self._last_thumb_bytes = data

    def _emit_thumb_async(self, url):
        if not url:
            return
        def _worker():
            data = _fetch_thumbnail_bytes(url)
            if data and not self._is_cancelled:
                self._store_thumb_bytes(data)
                try:
                    self.thumbnail_signal.emit(data)
                except RuntimeError:
                    pass
        threading.Thread(target=_worker, daemon=True).start()

    def run(self):
        try:
            self.options['progress_hooks'] = [self.progress_hook]
            self.options['postprocessor_hooks'] = [self.postprocessor_hook]
            self.options['post_hooks'] = [self.post_hook]
            temp_options = self.options.copy()
            temp_options['quiet'] = True
            temp_options['extract_flat'] = True
            with yt_dlp.YoutubeDL(temp_options) as ydl_info:
                info = ydl_info.extract_info(self.urls[0], download=False)
                if info and info.get('_type') == 'playlist' and ('entries' in info):
                    playlist_title = info.get('title')
                    if playlist_title:
                        self.is_playlist = True
                        self._playlist_title = playlist_title
                        self.playlist_name_signal.emit(playlist_title)
                        self.title_signal.emit(playlist_title)
                        safe_playlist_name = re.sub(r'[\\/:*?"<>|]', '', playlist_title)
                        base_path = self.options['outtmpl']
                        original_download_dir = os.path.dirname(base_path)
                        if not original_download_dir:
                            original_download_dir = '.'
                        playlist_dir = os.path.join(original_download_dir, safe_playlist_name)
                        self.options['outtmpl'] = os.path.join(
                            playlist_dir, '%(title)s.%(ext)s')
                        self.options['yes_playlist'] = True
                        self.options['ignoreerrors'] = True
                        thumb_url = _extract_thumbnail_url(info)
                        if thumb_url:
                            data = _fetch_thumbnail_bytes(thumb_url)
                            if data:
                                self._store_thumb_bytes(data)
                                self.thumbnail_signal.emit(data)
                                if self.options.get('writethumbnail'):
                                    _save_playlist_folder_cover(data, playlist_dir)
                elif info:
                    vid_title = info.get('title')
                    if vid_title:
                        self.title_signal.emit(vid_title)
                    thumb_url = _extract_thumbnail_url(info)
                    if thumb_url:
                        data = _fetch_thumbnail_bytes(thumb_url)
                        if data:
                            self._store_thumb_bytes(data)
                            self.thumbnail_signal.emit(data)
            self._raise_if_cancelled()
            self.ydl_instance = yt_dlp.YoutubeDL(self.options)
            with self.ydl_instance as ydl:
                ydl.download(self.urls)
            if self._is_cancelled:
                self.cancelled_signal.emit()
            else:
                self.finished_signal.emit(self.is_playlist)
        except DownloadCancelled:
            self.cancelled_signal.emit()
        except Exception as e:
            self.error_signal.emit(str(e))

    def _raise_if_cancelled(self):
        if self._is_cancelled:
            raise DownloadCancelledException('Download cancelled by user.')

    def _wait_while_paused(self):
        while self._is_paused and not self._is_cancelled:
            time.sleep(0.1)

    def progress_hook(self, d):
        self._raise_if_cancelled()
        if self._is_paused:
            self._wait_while_paused()
            self._raise_if_cancelled()
        if self.is_playlist:
            info_dict = d.get('info_dict') or {}
            vid_id = info_dict.get('id') or info_dict.get('title')
            if vid_id and vid_id != self._last_vid_id:
                self._last_vid_id = vid_id
                vtitle = info_dict.get('title') or ''
                idx = info_dict.get('playlist_index')
                total = info_dict.get('n_entries') or info_dict.get('playlist_count')
                if vtitle:
                    if idx and total:
                        self.title_signal.emit(f'{self._playlist_title}  •  [{idx}/{total}] {vtitle}')
                    else:
                        self.title_signal.emit(vtitle)
                self._emit_thumb_async(_extract_thumbnail_url(info_dict))
        self.progress_signal.emit(dict(d))

    def postprocessor_hook(self, d):
        self._raise_if_cancelled()
        if d.get('status') == 'started':
            if self._is_paused:
                self._wait_while_paused()
                self._raise_if_cancelled()
            pp = str(d.get('postprocessor') or '')
            if 'Merger' in pp:
                phase = 'Merging'
            elif 'ExtractAudio' in pp or 'VideoConvertor' in pp:
                phase = 'Converting'
            elif 'Thumbnail' in pp:
                phase = 'Embedding Art'
            else:
                phase = 'Processing'
            self.phase_signal.emit(phase)
        elif d.get('status') == 'finished':
            self.phase_signal.emit('Downloading')

    def post_hook(self, filepath):
        """Runs after EmbedThumbnail finishes on each file (single or playlist)."""
        if not self.options.get('writethumbnail') or not filepath:
            return
        embedded = _extract_embedded_cover_bytes(filepath)
        data = embedded
        if not data:
            with self._thumb_lock:
                data = self._last_thumb_bytes
        _write_freedesktop_thumbnail(filepath, data)

    def pause(self):
        if self._is_paused or self._is_cancelled:
            return
        self._is_paused = True
        self.paused_signal.emit()

    def resume(self):
        if not self._is_paused or self._is_cancelled:
            return
        self._is_paused = False
        self.resumed_signal.emit()

    def cancel(self):
        self._is_cancelled = True


# ---------------------------------------------------------------------------
# Preview worker
# ---------------------------------------------------------------------------

class PreviewWorker(QObject):
    preview_ready = pyqtSignal(dict)
    error_signal = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        try:
            ydl_opts = {
                'quiet': True,
                'socket_timeout': 10,
                'extract_flat': 'in_playlist',
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=False)
                thumbnail_url = _extract_thumbnail_url(info)
                if thumbnail_url:
                    thumb_data = _fetch_thumbnail_bytes(thumbnail_url, timeout=10)
                    if thumb_data:
                        info['thumbnail_data'] = thumb_data
                self.preview_ready.emit(info)
        except Exception as e:
            self.error_signal.emit(f"Failed to fetch info for '{self.url}': {str(e)}")


ANSI_RE = re.compile('\x1B(?:[@-Z\\\\-_]|\\[[0-?]*[ -/]*[@-~])')


def strip_ansi(text):
    return ANSI_RE.sub('', text or '')


def _format_bytes(num_bytes):
    """Format a byte count cleanly (e.g. '92.4 MB', '1.24 GB')."""
    try:
        val = float(num_bytes)
    except (TypeError, ValueError):
        return ''
    if val <= 0:
        return ''
    if val < 1024:
        return f'{int(val)} B'
    for unit in ('KB', 'MB'):
        val /= 1024.0
        if val < 1024.0:
            return f'{val:.1f} {unit}'
    val /= 1024.0
    return f'{val:.2f} GB'


def _format_eta(seconds):
    """Format ETA seconds concisely (e.g. '18s left', '2m 14s left')."""
    try:
        sec = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ''
    if sec < 0:
        return ''
    if sec < 60:
        return f'{sec}s left'
    mins, secs = divmod(sec, 60)
    if mins < 60:
        return f'{mins}m {secs:02d}s left'
    hrs, mins = divmod(mins, 60)
    return f'{hrs}h {mins:02d}m left'


URL_RE = re.compile(r'https?://[^\s<>"\'\)\]]+')

MEDIA_HOST_LABELS = {
    'youtube.com': ('YouTube', 'youtube'),
    'youtu.be': ('YouTube', 'youtube'),
    'tiktok.com': ('TikTok', 'tiktok'),
    'instagram.com': ('Instagram', 'instagram'),
    'twitter.com': ('Twitter / X', 'x-twitter'),
    'x.com': ('Twitter / X', 'x-twitter'),
    'facebook.com': ('Facebook', 'facebook'),
    'fb.watch': ('Facebook', 'facebook'),
    'vimeo.com': ('Vimeo', 'globe'),
    'reddit.com': ('Reddit', 'globe'),
    'redd.it': ('Reddit', 'globe'),
    'twitch.tv': ('Twitch', 'globe'),
    'soundcloud.com': ('SoundCloud', 'globe'),
    'dailymotion.com': ('Dailymotion', 'globe'),
    'dai.ly': ('Dailymotion', 'globe'),
    'bilibili.com': ('Bilibili', 'globe'),
    'b23.tv': ('Bilibili', 'globe'),
    'pinterest.com': ('Pinterest', 'globe'),
    'pin.it': ('Pinterest', 'globe'),
    'rumble.com': ('Rumble', 'globe'),
    'bandcamp.com': ('Bandcamp', 'globe'),
    'kick.com': ('Kick', 'globe'),
    'threads.net': ('Threads', 'globe'),
    'threads.com': ('Threads', 'globe'),
    'linkedin.com': ('LinkedIn', 'globe'),
    'loom.com': ('Loom', 'globe'),
    'streamable.com': ('Streamable', 'globe'),
    'odysee.com': ('Odysee', 'globe'),
    'mixcloud.com': ('Mixcloud', 'globe'),
    'ted.com': ('TED', 'globe'),
}


def _extract_urls_from_text(text):
    """Extract deduplicated http(s) URLs from arbitrary text."""
    seen = set()
    urls = []
    for match in URL_RE.findall(text or ''):
        url = match.rstrip('.,;:!?')
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _extract_urls_from_mime(mime_data):
    """Extract deduplicated http(s) URLs from a QMimeData drag payload."""
    seen = set()
    urls = []
    if mime_data is None:
        return urls
    if mime_data.hasUrls():
        for qurl in mime_data.urls():
            if qurl.scheme().lower() in ('http', 'https'):
                u = qurl.toString().strip()
                if u and u not in seen:
                    seen.add(u)
                    urls.append(u)
    if not urls and mime_data.hasText():
        urls = _extract_urls_from_text(mime_data.text())
    return urls


def _detect_media_platform(url):
    """Return (label, icon_name) for known media hosts, else (None, None)."""
    try:
        parsed = urlparse(url or '')
        if parsed.scheme.lower() not in ('http', 'https'):
            return None, None
        host = (parsed.netloc or '').split('@')[-1].split(':')[0].lower()
    except Exception:
        return None, None
    for prefix in ('www.', 'm.', 'mobile.'):
        if host.startswith(prefix):
            host = host[len(prefix):]
    for domain, info in MEDIA_HOST_LABELS.items():
        if host == domain or host.endswith(f'.{domain}'):
            return info
    return None, None


def _is_clipboard_media_url(url):
    """True if a clipboard URL looks like a supported video/media link."""
    label, _ = _detect_media_platform(url)
    if label is not None:
        return True
    try:
        parsed = urlparse(url or '')
        if parsed.scheme.lower() not in ('http', 'https'):
            return False
        path_lower = (parsed.path or '').lower()
    except Exception:
        return False
    return any(seg in path_lower for seg in ('/watch', '/video', '/reel', '/shorts', '/clip'))


PREVIEW_QUALITY_TIERS = (
    (2160, '2160p (4K)', '4K'),
    (1440, '1440p (2K)', '2K'),
    (1080, '1080p (Full HD)', '1080p'),
    (720, '720p (HD)', '720p'),
    (480, '480p (SD)', '480p'),
    (360, '360p', '360p'),
)


def _estimate_format_size(fmt, duration):
    sz = fmt.get('filesize') or fmt.get('filesize_approx')
    if sz:
        try:
            if float(sz) > 0:
                return float(sz)
        except (TypeError, ValueError):
            pass
    tbr = fmt.get('tbr') or fmt.get('abr') or fmt.get('vbr')
    if tbr and duration > 0:
        try:
            est = float(tbr) * 1000.0 / 8.0 * float(duration)
            if est > 0:
                return est
        except (TypeError, ValueError):
            pass
    return 0.0


def _extract_preview_format_pills(info):
    """Return up to 4 clickable format/size pill dicts from yt-dlp info."""
    formats = info.get('formats') or []
    if not formats:
        return []
    try:
        duration = float(info.get('duration') or 0)
    except (TypeError, ValueError):
        duration = 0.0

    best_audio_sz = 0.0
    for f in formats:
        vcodec = f.get('vcodec')
        acodec = f.get('acodec')
        if vcodec == 'none' and acodec and acodec != 'none':
            sz = _estimate_format_size(f, duration)
            if sz > best_audio_sz:
                best_audio_sz = sz

    tier_best = {}
    for f in formats:
        vcodec = f.get('vcodec')
        if not vcodec or vcodec == 'none':
            continue
        height = f.get('height') or 0
        try:
            height = int(height)
        except (TypeError, ValueError):
            continue
        matched = None
        for min_h, combo_opt, short_lbl in PREVIEW_QUALITY_TIERS:
            if height >= min_h:
                matched = (min_h, combo_opt, short_lbl)
                break
        if matched is None:
            continue
        min_h, combo_opt, short_lbl = matched
        sz = _estimate_format_size(f, duration)
        has_audio = bool(f.get('acodec') and f.get('acodec') != 'none')
        total_sz = sz if (has_audio or sz <= 0) else (sz + best_audio_sz)
        # Prefer mp4 and largest estimated bitrate/size within the tier
        score = (1 if f.get('ext') == 'mp4' else 0, total_sz)
        prev = tier_best.get(min_h)
        if prev is None or score > prev[0]:
            tier_best[min_h] = (score, combo_opt, short_lbl, total_sz)

    pills = []
    for min_h in sorted(tier_best.keys(), reverse=True)[:3]:
        _, combo_opt, short_lbl, total_sz = tier_best[min_h]
        sz_str = _format_bytes(total_sz)
        pills.append({
            'mode': 'video',
            'quality': combo_opt,
            'label': f'{short_lbl} • {sz_str}' if sz_str else short_lbl,
        })

    if best_audio_sz > 0 or pills:
        aud_str = _format_bytes(best_audio_sz)
        pills.append({
            'mode': 'audio',
            'quality': None,
            'label': f'MP3 • {aud_str}' if aud_str else 'Audio MP3',
        })
    return pills


def build_download_options(download_path, fmt, quality, audio,
                           multi_threading=True, auto_convert=True,
                           embed_thumbnails=True):
    """Turn the Format / Quality / Audio choices into yt-dlp options."""
    options = {
        'outtmpl': os.path.join(download_path, '%(title)s.%(ext)s'),
        'noprogress': True,
        'external_downloader_args': ['-loglevel', 'error', '-y'],
    }
    if multi_threading:
        options['concurrent_fragment_downloads'] = 4

    match = re.search(r'(\d+)\s*kbps', audio)
    audio_kbps = match.group(1) if match else '128'

    if fmt.startswith('MP3'):
        options['format'] = 'bestaudio/best'
        options['extract_audio'] = True
        options['audio_format'] = 'mp3'
        pps = [
            {'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': audio_kbps},
            {'key': 'FFmpegMetadata'},
        ]
        if embed_thumbnails:
            options['writethumbnail'] = True
            pps.append({'key': 'FFmpegThumbnailsConvertor', 'format': 'jpg'})
            pps.append({'key': 'EmbedThumbnail', 'already_have_thumbnail': False})
        options['postprocessors'] = pps
    else:
        if quality.startswith('Best'):
            options['format'] = ('bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best'
                                  if auto_convert else 'bestvideo+bestaudio/best')
        else:
            height_match = re.search(r'(\d+)p', quality)
            h = height_match.group(1) if height_match else '1080'
            options['format'] = (
                f'bestvideo[ext=mp4][height<={h}]+bestaudio[ext=m4a]/best[ext=mp4]/best'
                if auto_convert else f'bestvideo[height<={h}]+bestaudio/best'
            )
        pps = []
        if auto_convert:
            options['merge_output_format'] = 'mp4'
            # Scope -b:a strictly to Merger so EmbedThumbnail's ffmpeg pass isn't affected
            options['postprocessor_args'] = {'merger': ['-b:a', f'{audio_kbps}k']}
        if embed_thumbnails:
            options['writethumbnail'] = True
            options['merge_output_format'] = 'mp4'
            if not auto_convert:
                pps.append({'key': 'FFmpegVideoRemuxer', 'preferedformat': 'mp4'})
            pps.append({'key': 'FFmpegMetadata'})
            pps.append({'key': 'FFmpegThumbnailsConvertor', 'format': 'jpg'})
            pps.append({'key': 'EmbedThumbnail', 'already_have_thumbnail': False})
        if pps:
            options['postprocessors'] = pps
    return options


# ---------------------------------------------------------------------------
# DownloadTask - a lightweight controller that owns one download's worker
# thread and can be observed by more than one widget at a time (e.g. the
# same download shows up on both the Home and Downloads pages).
# ---------------------------------------------------------------------------

class DownloadTask(QObject):
    progress_changed = pyqtSignal(float, str)   # percent, speed text
    status_changed = pyqtSignal(str)
    thumbnail_changed = pyqtSignal()
    title_changed = pyqtSignal(str)
    finished = pyqtSignal(bool, str)            # success, message

    def __init__(self, url, options, title, subtitle, thumb_pixmap=None,
                 ffmpeg_path=None, save_path=None):
        super().__init__()
        self.url = url
        self.options = options
        self.title = title
        self.subtitle = subtitle
        self.thumb_pixmap = thumb_pixmap
        self.ffmpeg_path = ffmpeg_path
        self.save_path = save_path
        self.percent = 0.0
        self.speed = ''
        self.eta = ''
        self.size_text = ''
        self.status = 'Queued'
        self.started = False
        self.thread = None
        self.worker = None

    def start(self):
        if self.started or self.status in TERMINAL_STATUSES:
            return
        if self.ffmpeg_path and os.path.isfile(self.ffmpeg_path):
            self.options['ffmpeg_location'] = os.path.dirname(self.ffmpeg_path)

        self.started = True
        self.thread = QThread()
        self.worker = DownloadWorker([self.url], self.options)
        self.worker.moveToThread(self.thread)

        self.thread.started.connect(self.worker.run)
        self.worker.progress_signal.connect(self._on_progress)
        self.worker.phase_signal.connect(self._set_status)
        self.worker.finished_signal.connect(self._on_finished)
        self.worker.error_signal.connect(self._on_error)
        self.worker.cancelled_signal.connect(self._on_cancelled)
        self.worker.paused_signal.connect(lambda: self._set_status('Paused'))
        self.worker.resumed_signal.connect(lambda: self._set_status('Downloading'))
        self.worker.playlist_name_signal.connect(
            lambda name: self._set_status(f'Playlist: {name}'))
        self.worker.thumbnail_signal.connect(self._on_thumbnail_bytes)
        self.worker.title_signal.connect(self._on_title)

        self.worker.finished_signal.connect(self.thread.quit)
        self.worker.error_signal.connect(self.thread.quit)
        self.worker.cancelled_signal.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)

        self._set_status('Fetching')
        self.thread.start()

    def _set_status(self, status):
        if status == self.status:
            return
        if self.status in TERMINAL_STATUSES:
            return
        if self.status == 'Paused' and status not in TERMINAL_STATUSES:
            return
        self.status = status
        self.status_changed.emit(status)

    @staticmethod
    def _clean_metric(val):
        s = strip_ansi(str(val or '')).strip()
        if not s or s.lower() in ('n/a', 'unknown', 'unknown b/s', 'none', 'null'):
            return ''
        return s

    def telemetry_text(self):
        st = self.status
        if st == 'Queued':
            return 'Waiting in queue…'
        if st == 'Fetching':
            return 'Resolving media streams…'
        if st == 'Merging':
            return 'Merging video & audio streams…'
        if st == 'Converting':
            return 'Converting media with ffmpeg…'
        if st == 'Embedding Art':
            return 'Embedding thumbnail cover art…'
        if st == 'Processing':
            return 'Finalizing file…'
        if st == 'Paused':
            parts = [p for p in ('Paused', self.size_text) if p]
            return '  •  '.join(parts)
        parts = [p for p in (self.speed, self.eta, self.size_text) if p]
        return '  •  '.join(parts) if parts else 'Starting…'

    def _on_progress(self, d):
        if d.get('status') == 'downloading':
            if self.status in ('Queued', 'Fetching', 'Merging', 'Converting', 'Processing', 'Converting...'):
                self._set_status('Downloading')
            dl_bytes = d.get('downloaded_bytes')
            tot_bytes = d.get('total_bytes') or d.get('total_bytes_estimate')
            percent = None
            if dl_bytes is not None and tot_bytes:
                try:
                    percent = (float(dl_bytes) / float(tot_bytes)) * 100.0
                except (TypeError, ValueError, ZeroDivisionError):
                    percent = None
            if percent is None:
                percent_str = strip_ansi(d.get('_percent_str', '')).replace('%', '').strip()
                try:
                    percent = float(percent_str)
                except ValueError:
                    percent = self.percent
            percent = max(0.0, min(100.0, percent))

            spd_num = d.get('speed')
            spd_fmt = _format_bytes(spd_num) if spd_num is not None else ''
            if spd_fmt:
                speed = f'{spd_fmt}/s'
            else:
                speed = self._clean_metric(d.get('_speed_str', ''))

            eta_num = d.get('eta')
            eta_fmt = _format_eta(eta_num) if eta_num is not None else ''
            if eta_fmt:
                eta = eta_fmt
            else:
                raw_eta = self._clean_metric(d.get('_eta_str', ''))
                eta = f'{raw_eta} left' if raw_eta else ''

            dl_fmt = _format_bytes(dl_bytes) if dl_bytes is not None else ''
            tot_fmt = _format_bytes(tot_bytes) if tot_bytes is not None else ''
            if dl_fmt and tot_fmt:
                size_text = f'{dl_fmt} / {tot_fmt}'
            elif dl_fmt:
                size_text = dl_fmt
            else:
                size_text = self._clean_metric(d.get('_total_bytes_str', '') or d.get('_total_bytes_estimate_str', ''))

            self.percent = percent
            if speed:
                self.speed = speed
            if eta:
                self.eta = eta
            if size_text:
                self.size_text = size_text
            self.progress_changed.emit(percent, self.speed)

    def _on_thumbnail_bytes(self, data):
        if not data:
            return
        pm = QPixmap()
        if pm.loadFromData(data):
            self.thumb_pixmap = pm
            self.thumbnail_changed.emit()

    def _on_title(self, title):
        if title and title != self.title:
            self.title = title
            self.title_changed.emit(title)

    def _on_finished(self, is_playlist):
        if self.status in TERMINAL_STATUSES:
            return
        self.status = 'Completed'
        self.percent = 100.0
        self.progress_changed.emit(100.0, '')
        self.finished.emit(True, '')

    def _on_error(self, message):
        if self.status in TERMINAL_STATUSES:
            return
        self.status = 'Failed'
        self.finished.emit(False, message)

    def _on_cancelled(self):
        if self.status in TERMINAL_STATUSES:
            return
        self.status = 'Cancelled'
        self.finished.emit(False, 'Cancelled')

    def pause(self):
        if self.status in TERMINAL_STATUSES or self.status == 'Paused':
            return
        if not self.worker:
            return
        self.worker.pause()
        self._set_status('Paused')

    def resume(self):
        if self.status != 'Paused':
            return
        self.status = 'Downloading'
        self.status_changed.emit(self.status)
        if self.worker:
            self.worker.resume()

    def cancel(self):
        if self.status in TERMINAL_STATUSES:
            return
        if self.worker:
            self.worker.cancel()
        else:
            self._on_cancelled()


# ---------------------------------------------------------------------------
# Themes
# ---------------------------------------------------------------------------

THEMES = {
    'Fantasy Purple': dict(
        bg1='#080b16', bg2='#101528', sidebar='#0b0f1d', panel='#11172b', card='#161e36',
        input_bg='#0c1122', border='rgba(255, 255, 255, 0.08)',
        border_strong='rgba(255, 255, 255, 0.16)', accent1='#8b5cf6', accent2='#6366f1',
        accent_soft='rgba(139, 92, 246, 0.16)', accent_border='rgba(139, 92, 246, 0.45)',
        text='#eef1ff', muted='#8b95b8', danger='#f43f5e',
        danger_soft='rgba(244, 63, 94, 0.12)', off_track='#262f4d',
        hover_bg='rgba(255, 255, 255, 0.05)',
    ),
    'Midnight Blue': dict(
        bg1='#050a14', bg2='#0b1628', sidebar='#070d1a', panel='#0d1729', card='#122038',
        input_bg='#091120', border='rgba(255, 255, 255, 0.08)',
        border_strong='rgba(255, 255, 255, 0.16)', accent1='#3b82f6', accent2='#06b6d4',
        accent_soft='rgba(59, 130, 246, 0.16)', accent_border='rgba(59, 130, 246, 0.45)',
        text='#eaf2ff', muted='#7e93b4', danger='#f43f5e',
        danger_soft='rgba(244, 63, 94, 0.12)', off_track='#1e2f4a',
        hover_bg='rgba(255, 255, 255, 0.05)',
    ),
    'Dark Forest': dict(
        bg1='#07100c', bg2='#0e1d15', sidebar='#09140e', panel='#0f1e16', card='#14281e',
        input_bg='#0b1711', border='rgba(255, 255, 255, 0.08)',
        border_strong='rgba(255, 255, 255, 0.16)', accent1='#22c55e', accent2='#14b8a6',
        accent_soft='rgba(34, 197, 94, 0.16)', accent_border='rgba(34, 197, 94, 0.45)',
        text='#e9f7ee', muted='#80a292', danger='#f87171',
        danger_soft='rgba(248, 113, 113, 0.12)', off_track='#213b2e',
        hover_bg='rgba(255, 255, 255, 0.05)',
    ),
    'Crimson Dusk': dict(
        bg1='#12080d', bg2='#200e17', sidebar='#160a10', panel='#1e0f18', card='#291521',
        input_bg='#170b12', border='rgba(255, 255, 255, 0.08)',
        border_strong='rgba(255, 255, 255, 0.16)', accent1='#f43f5e', accent2='#f97316',
        accent_soft='rgba(244, 63, 94, 0.16)', accent_border='rgba(244, 63, 94, 0.45)',
        text='#ffeff3', muted='#be8b98', danger='#fb7185',
        danger_soft='rgba(251, 113, 133, 0.12)', off_track='#402130',
        hover_bg='rgba(255, 255, 255, 0.05)',
    ),
}

THEME_BANNERS = {
    'Fantasy Purple': ('assets/banners/fantasy_purple.png', 'Arcane Citadel'),
    'Midnight Blue': ('assets/banners/midnight_blue.png', 'Sapphire Fjord'),
    'Dark Forest': ('assets/banners/dark_forest.png', 'Emerald Sanctuary'),
    'Crimson Dusk': ('assets/banners/crimson_dusk.png', 'Crimson Spire'),
}


def _resolve_banner_path(theme_name):
    """Return (abs_image_path, realm_name) for a theme, falling back safely."""
    root = os.path.dirname(os.path.abspath(__file__))
    rel, realm = THEME_BANNERS.get(theme_name, THEME_BANNERS['Fantasy Purple'])
    abs_path = os.path.join(root, rel)
    if os.path.isfile(abs_path):
        return abs_path, realm
    fallback = os.path.join(root, 'assets', 'wizvid_banner1.png')
    return fallback, realm


def build_stylesheet(t):
    return f"""
        QWidget {{
            background: transparent;
            color: {t['text']};
            font-family: 'Cantarell', 'Roboto', 'Inter', 'Segoe UI', 'Ubuntu', sans-serif;
            font-size: 13px;
        }}
        QWidget#root {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t['bg1']}, stop:1 {t['bg2']});
        }}
        QDialog, QMessageBox {{
            background-color: {t['panel']};
        }}
        QWidget#sidebar {{
            background-color: {t['sidebar']};
            border-right: 1px solid {t['border']};
        }}
        QLabel#logoTitle {{
            font-size: 19px;
            font-weight: 800;
            color: {t['text']};
        }}
        QLabel#logoSubtitle {{
            font-size: 9px;
            font-weight: 700;
            letter-spacing: 1.4px;
            color: {t['muted']};
        }}
        QLabel#versionPill {{
            background-color: {t['hover_bg']};
            border: 1px solid {t['border']};
            border-radius: 8px;
            padding: 2px 10px;
            color: {t['muted']};
            font-size: 11px;
            font-weight: 600;
        }}
        QFrame#divider {{
            background-color: {t['border']};
            max-height: 1px;
            min-height: 1px;
            border: none;
        }}
        QPushButton#navButton {{
            text-align: left;
            padding: 9px 14px;
            border-radius: 10px;
            border: 1px solid transparent;
            background: transparent;
            color: {t['muted']};
            font-weight: 600;
            font-size: 13px;
        }}
        QPushButton#navButton:hover {{
            background-color: {t['hover_bg']};
            color: {t['text']};
        }}
        QPushButton#navButton:checked {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['text']};
            font-weight: 700;
        }}
        QFrame#banner {{
            border-radius: 16px;
            background-color: {t['panel']};
            border: none;
        }}
        QLabel#bannerPill {{
            background-color: rgba(8, 11, 22, 0.68);
            color: rgba(255, 255, 255, 0.92);
            border: 1px solid rgba(255, 255, 255, 0.16);
            border-radius: 10px;
            padding: 4px 10px;
            font-size: 11px;
            font-weight: 600;
        }}
        QLabel#pageTitle {{
            font-size: 24px;
            font-weight: 800;
            color: {t['text']};
        }}
        QLineEdit, QTextEdit {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 8px 12px;
            color: {t['text']};
        }}
        QLineEdit:hover, QTextEdit:hover {{
            border: 1px solid {t['border_strong']};
        }}
        QLineEdit:focus, QTextEdit:focus {{
            border: 1px solid {t['accent1']};
        }}
        QLineEdit#urlInput {{
            border-radius: 12px;
            font-size: 13.5px;
        }}
        QComboBox {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 7px 32px 7px 12px;
            color: {t['text']};
            min-height: 22px;
            min-width: 96px;
            font-weight: 500;
        }}
        QComboBox:hover {{
            border: 1px solid {t['border_strong']};
        }}
        QComboBox:on, QComboBox:focus {{
            border: 1px solid {t['accent1']};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 28px;
            background: transparent;
        }}
        QComboBox::down-arrow {{
            image: none;
            width: 0px;
            height: 0px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {t['panel']};
            border: 1px solid {t['border_strong']};
            border-radius: 10px;
            padding: 4px;
            color: {t['text']};
            selection-background-color: {t['accent_soft']};
            selection-color: {t['text']};
            outline: none;
        }}
        QComboBox QAbstractItemView::item {{
            padding: 6px 10px;
            border-radius: 6px;
        }}
        QPushButton {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 8px 14px;
            color: {t['text']};
            font-weight: 600;
        }}
        QPushButton:hover {{
            border: 1px solid {t['border_strong']};
            background-color: {t['hover_bg']};
        }}
        QPushButton#primaryBtn {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t['accent1']}, stop:1 {t['accent2']});
            border: 1px solid rgba(255, 255, 255, 0.14);
            color: #ffffff;
            font-size: 14px;
            font-weight: 700;
            padding: 11px 18px;
            border-radius: 12px;
        }}
        QPushButton#primaryBtn:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t['accent2']}, stop:1 {t['accent1']});
            border: 1px solid rgba(255, 255, 255, 0.28);
        }}
        QPushButton#primaryBtn:disabled {{
            opacity: 0.6;
        }}
        QPushButton#secondaryAccentBtn {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['text']};
            font-size: 13px;
            font-weight: 700;
            padding: 10px 16px;
            border-radius: 12px;
        }}
        QPushButton#secondaryAccentBtn:hover {{
            background-color: {t['accent1']};
            border: 1px solid {t['accent1']};
            color: #ffffff;
        }}
        QPushButton#batchBtn {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 12px;
            padding: 10px 14px;
            color: {t['muted']};
            font-size: 12.5px;
            font-weight: 600;
        }}
        QPushButton#batchBtn:hover {{
            border: 1px solid {t['border_strong']};
            color: {t['text']};
            background-color: {t['hover_bg']};
        }}
        QPushButton#batchBtn:checked {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['text']};
            font-weight: 700;
        }}
        QFrame#clipboardChip {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            border-radius: 10px;
        }}
        QPushButton#chipActionBtn {{
            background-color: {t['accent1']};
            border: none;
            border-radius: 7px;
            padding: 5px 11px;
            color: #ffffff;
            font-size: 11.5px;
            font-weight: 700;
        }}
        QPushButton#chipActionBtn:hover {{
            background-color: {t['accent2']};
        }}
        QPushButton#chipCloseBtn {{
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 4px;
            min-width: 24px;
            max-width: 24px;
        }}
        QPushButton#chipCloseBtn:hover {{
            background-color: {t['hover_bg']};
        }}
        QPushButton#formatPill {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 7px;
            padding: 3px 9px;
            color: {t['muted']};
            font-size: 11px;
            font-weight: 600;
        }}
        QPushButton#formatPill:hover {{
            border: 1px solid {t['border_strong']};
            color: {t['text']};
        }}
        QPushButton#formatPill:checked {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['text']};
            font-weight: 700;
        }}
        QLabel#playlistBadge {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            border-radius: 7px;
            padding: 2px 8px;
            color: {t['accent1']};
            font-size: 10.5px;
            font-weight: 700;
        }}
        QFrame#statTile {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 12px;
        }}
        QLabel#statValue {{
            font-size: 20px;
            font-weight: 800;
            color: {t['text']};
        }}
        QLabel#statValueAccent {{
            font-size: 20px;
            font-weight: 800;
            color: {t['accent1']};
        }}
        QLabel#statValueSuccess {{
            font-size: 20px;
            font-weight: 800;
            color: #22c55e;
        }}
        QPushButton#subtleLinkBtn {{
            background: transparent;
            border: 1px solid {t['border']};
            border-radius: 9px;
            padding: 7px 12px;
            color: {t['muted']};
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#subtleLinkBtn:hover {{
            border: 1px solid {t['border_strong']};
            color: {t['text']};
            background-color: {t['hover_bg']};
        }}
        QPushButton#folderPill {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 7px 12px;
            color: {t['text']};
            font-size: 12.5px;
            font-weight: 500;
            text-align: left;
        }}
        QPushButton#folderPill:hover {{
            border: 1px solid {t['border_strong']};
        }}
        QFrame#segmentTrack {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
        }}
        QPushButton#segmentBtn {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 7px;
            padding: 5px 9px;
            color: {t['muted']};
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#segmentBtn:hover {{
            color: {t['text']};
            background: transparent;
            border: 1px solid transparent;
        }}
        QPushButton#segmentBtn:checked {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['text']};
            font-weight: 700;
        }}
        QPushButton#themeBtn {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 9px 14px;
            color: {t['muted']};
            font-weight: 600;
        }}
        QPushButton#themeBtn:hover {{
            border: 1px solid {t['border_strong']};
            color: {t['text']};
            background-color: {t['hover_bg']};
        }}
        QPushButton#themeBtn:checked {{
            background-color: {t['accent_soft']};
            border: 1px solid {t['accent1']};
            color: {t['text']};
            font-weight: 700;
        }}
        QFrame#stepper {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
        }}
        QPushButton#stepperBtn {{
            background: transparent;
            border: none;
            border-radius: 7px;
            color: {t['text']};
            font-size: 15px;
            font-weight: 700;
            min-width: 28px;
            max-width: 28px;
            min-height: 28px;
            max-height: 28px;
            padding: 0px;
        }}
        QPushButton#stepperBtn:hover {{
            background-color: {t['hover_bg']};
            color: {t['accent1']};
            border: none;
        }}
        QPushButton#stepperBtn:disabled {{
            color: {t['border_strong']};
        }}
        QLabel#stepperValue {{
            font-size: 13px;
            font-weight: 700;
            color: {t['text']};
            min-width: 24px;
        }}
        QPushButton#iconBtn {{
            background-color: {t['hover_bg']};
            border: 1px solid {t['border']};
            border-radius: 8px;
            padding: 6px;
            min-width: 28px;
            max-width: 34px;
        }}
        QPushButton#iconBtn:hover {{
            border: 1px solid {t['border_strong']};
        }}
        QPushButton#dangerBtn {{
            color: {t['danger']};
            border: 1px solid transparent;
            background-color: {t['danger_soft']};
            border-radius: 9px;
            padding: 6px 12px;
            font-weight: 600;
        }}
        QPushButton#dangerBtn:hover {{
            border: 1px solid {t['danger']};
            background-color: {t['danger_soft']};
        }}
        QPushButton#tabBtn {{
            background: transparent;
            border: none;
            border-bottom: 2px solid transparent;
            padding: 6px 8px 9px 8px;
            color: {t['muted']};
            font-weight: 700;
            border-radius: 0px;
        }}
        QPushButton#tabBtn:hover {{
            color: {t['text']};
            background: transparent;
            border: none;
            border-bottom: 2px solid {t['border_strong']};
        }}
        QPushButton#tabBtn:checked {{
            color: {t['text']};
            border: none;
            border-bottom: 2px solid {t['accent1']};
            background: transparent;
        }}
        QFrame#heroCard, QFrame#card, QFrame#panel {{
            background-color: {t['panel']};
            border: 1px solid {t['border']};
            border-radius: 16px;
        }}
        QFrame#previewCard {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 12px;
        }}
        QFrame#downloadItem {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 12px;
        }}
        QFrame#downloadItem:hover {{
            border: 1px solid {t['border_strong']};
        }}
        QFrame#emptyState {{
            background-color: transparent;
            border: 1px dashed {t['border_strong']};
            border-radius: 14px;
        }}
        QLabel#emptyIconBadge {{
            background-color: {t['accent_soft']};
            border-radius: 22px;
        }}
        QToolButton#platformTile {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 12px;
            padding: 10px 6px;
            color: {t['muted']};
            font-size: 11px;
            font-weight: 600;
        }}
        QToolButton#platformTile:hover {{
            border: 1px solid {t['accent_border']};
            background-color: {t['hover_bg']};
            color: {t['text']};
        }}
        QToolButton#platformTile:pressed {{
            background-color: {t['input_bg']};
        }}
        QPushButton#platformChip {{
            background-color: {t['card']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 8px 10px;
            color: {t['text']};
            font-size: 12px;
            font-weight: 600;
            text-align: left;
        }}
        QPushButton#platformChip:hover {{
            border: 1px solid {t['accent_border']};
            background-color: {t['hover_bg']};
        }}
        QPushButton#platformChip:pressed {{
            background-color: {t['input_bg']};
        }}
        QListWidget#siteList {{
            background-color: {t['input_bg']};
            border: 1px solid {t['border']};
            border-radius: 10px;
            padding: 4px;
            color: {t['text']};
            outline: none;
        }}
        QListWidget#siteList::item {{
            padding: 6px 10px;
            border-radius: 6px;
        }}
        QListWidget#siteList::item:hover {{
            background-color: {t['hover_bg']};
        }}
        QListWidget#siteList::item:selected {{
            background-color: {t['accent_soft']};
            color: {t['text']};
        }}
        QLabel#panelTitle, QLabel#sectionTitle {{
            font-size: 14px;
            font-weight: 700;
            color: {t['text']};
        }}
        QLabel#fieldLabel {{
            color: {t['muted']};
            font-size: 11.5px;
            font-weight: 600;
        }}
        QLabel#muted {{ color: {t['muted']}; font-size: 12px; }}
        QLabel#itemTitle {{ font-size: 13px; font-weight: 700; color: {t['text']}; }}
        QLabel#itemMeta {{ font-size: 11px; color: {t['muted']}; }}
        QProgressBar {{
            border: none;
            border-radius: 4px;
            background-color: {t['input_bg']};
            max-height: 7px;
            min-height: 7px;
        }}
        QProgressBar::chunk {{
            border-radius: 4px;
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t['accent1']}, stop:1 {t['accent2']});
        }}
        QScrollArea {{ border: none; background: transparent; }}
        QScrollBar:vertical {{ width: 7px; background: transparent; margin: 2px 0; }}
        QScrollBar::handle:vertical {{ background: {t['border_strong']}; border-radius: 3px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: {t['accent_border']}; }}
        QScrollBar:horizontal {{ height: 0px; background: transparent; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QAbstractScrollArea::corner {{ background: transparent; border: none; }}
    """


# ---------------------------------------------------------------------------
# SVG icon helpers (assets/icons/*.svg)
# ---------------------------------------------------------------------------

ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'icons')
APP_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'wizvid.svg')
APP_VERSION = '2.0'
_icon_cache = {}
CURRENT_THEME = THEMES['Fantasy Purple']


def _resolve_color(color):
    """Map a theme key ('text', 'muted', 'danger', ...) or '#rrggbb' to a hex."""
    if not color:
        return None
    if color.startswith('#'):
        return color
    return CURRENT_THEME.get(color, color)


def icon_pixmap(name, size=20, color=None):
    """Load assets/icons/<name>.svg and render it at `size` x `size`.

    `color` may be a '#rrggbb' literal (already resolved); it replaces the
    SVG's currentColor (Lucide/Tabler are stroke-based). Brand icons pass
    color=None and keep their baked-in colors.
    """
    key = (name, size, color)
    if key in _icon_cache:
        return _icon_cache[key]
    path = os.path.join(ICONS_DIR, f'{name}.svg')
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            svg = fh.read()
        if color:
            svg = svg.replace('currentColor', color)
            if name in ('tiktok', 'x-twitter'):
                svg = svg.replace('fill="#FFFFFF"', f'fill="{color}"')
        renderer = QSvgRenderer(QByteArray(svg.encode('utf-8')))
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        painter.end()
    except Exception:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
    _icon_cache[key] = pixmap
    return pixmap


def apply_widget_icon(w):
    """(Re-)apply the icon stored in a widget's wiz_icon* properties."""
    name = w.property('wiz_icon')
    if not name:
        return
    size = int(w.property('wiz_icon_size') or 16)
    color = w.property('wiz_icon_color')
    checked_color = w.property('wiz_icon_checked_color')
    if checked_color and isinstance(w, QAbstractButton) and w.isChecked():
        color = checked_color
    pm = icon_pixmap(name, size, _resolve_color(color))
    if isinstance(w, QLabel):
        w.setPixmap(pm)
    else:
        w.setIcon(QIcon(pm))
        w.setIconSize(QSize(size, size))


def set_btn_icon(btn, name, size=16, color='text', checked_color=None):
    btn.setProperty('wiz_icon', name)
    btn.setProperty('wiz_icon_size', size)
    btn.setProperty('wiz_icon_color', color)
    if checked_color:
        btn.setProperty('wiz_icon_checked_color', checked_color)
        if not btn.property('wiz_icon_hooked'):
            btn.setProperty('wiz_icon_hooked', True)
            btn.toggled.connect(lambda _=False, b=btn: apply_widget_icon(b))
    apply_widget_icon(btn)


def icon_text(name, text, size=16, color='text', object_name=None):
    """A small widget with an icon followed by a text label."""
    widget = QWidget()
    row = QHBoxLayout(widget)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    icon_lbl = QLabel()
    icon_lbl.setProperty('wiz_icon', name)
    icon_lbl.setProperty('wiz_icon_size', size)
    icon_lbl.setProperty('wiz_icon_color', color)
    apply_widget_icon(icon_lbl)
    row.addWidget(icon_lbl)
    text_lbl = QLabel(text)
    if object_name:
        text_lbl.setObjectName(object_name)
    row.addWidget(text_lbl)
    row.addStretch()
    return widget


def logo_pixmap(size=24):
    """App logo rendered from assets/wizvid.svg (falls back to gradient badge)."""
    if os.path.isfile(APP_ICON_PATH):
        key = ('__logo__', size)
        if key in _icon_cache:
            return _icon_cache[key]
        try:
            renderer = QSvgRenderer(APP_ICON_PATH)
            if renderer.isValid():
                pixmap = QPixmap(size, size)
                pixmap.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pixmap)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                renderer.render(painter, QRectF(0, 0, size, size))
                painter.end()
                _icon_cache[key] = pixmap
                return pixmap
        except Exception:
            pass
    c1 = _resolve_color('accent1')
    c2 = _resolve_color('accent2')
    key = ('__logo_fallback__', size, c1, c2)
    if key in _icon_cache:
        return _icon_cache[key]
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor(c1))
    grad.setColorAt(1.0, QColor(c2))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(grad))
    painter.drawRoundedRect(pixmap.rect(), size * 0.28, size * 0.28)
    glyph = int(size * 0.64)
    painter.drawPixmap(
        (size - glyph) // 2, (size - glyph) // 2,
        icon_pixmap('wand-sparkles', glyph, '#ffffff'))
    painter.end()
    _icon_cache[key] = pixmap
    return pixmap


def app_icon():
    """Multi-size QIcon for window, taskbar, and system tray."""
    icon = QIcon()
    for s in (24, 32, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(s))
    return icon


def _round_pixmap(pixmap, w, h, radius=10):
    """Cover-scale a pixmap to w x h and clip to smooth rounded corners."""
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    if pixmap is None or pixmap.isNull():
        return out
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    painter.setClipPath(clip)
    scaled = pixmap.scaled(
        w, h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation)
    painter.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
    painter.end()
    return out


def make_placeholder_pixmap(w, h, icon_name='film'):
    pixmap = QPixmap(w, h)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(_resolve_color('input_bg'))))
    painter.drawRoundedRect(pixmap.rect(), 10, 10)
    icon_size = max(16, int(min(w, h) * 0.42))
    icon_pm = icon_pixmap(icon_name, icon_size, _resolve_color('muted'))
    painter.drawPixmap((w - icon_size) // 2, (h - icon_size) // 2, icon_pm)
    painter.end()
    return pixmap


class ModernComboBox(QComboBox):
    """ComboBox with a custom antialiased chevron replacing Qt's native arrow."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(38)
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(6)

    def showPopup(self):
        fm = self.fontMetrics()
        longest = max(
            (fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
            default=0)
        self.view().setMinimumWidth(max(self.width(), longest + 36))
        super().showPopup()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color_key = 'accent1' if (self.underMouse() or self.hasFocus()) else 'muted'
        pen = QPen(QColor(_resolve_color(color_key)), 1.75)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 16.0
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(cx - 4.0, cy - 2.0)
        path.lineTo(cx, cy + 2.5)
        path.lineTo(cx + 4.0, cy - 2.0)
        painter.drawPath(path)
        painter.end()


class ElidedPathButton(QPushButton):
    """Folder-picker pill that elides its path dynamically so narrow windows never clip."""

    def __init__(self, path='', parent=None):
        super().__init__(parent)
        self._full_path = ''
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(110)
        self.setFixedHeight(38)
        self.setFullPath(path)

    def minimumSizeHint(self):
        return QSize(110, 38)

    def setFullPath(self, path):
        self._full_path = path or ''
        self.setToolTip(self._full_path)
        self._update_elided_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self):
        avail = max(48, self.width() - 44)
        elided = self.fontMetrics().elidedText(
            self._full_path, Qt.TextElideMode.ElideMiddle, avail)
        self.setText(f' {elided}')


class StepperControl(QFrame):
    """Clean modern - / + integer stepper replacing default QSpinBox."""
    valueChanged = pyqtSignal(int)

    def __init__(self, minimum=1, maximum=6, value=2, parent=None):
        super().__init__(parent)
        self.setObjectName('stepper')
        self._min = int(minimum)
        self._max = int(maximum)
        self._value = max(self._min, min(self._max, int(value)))

        h = QHBoxLayout(self)
        h.setContentsMargins(3, 3, 3, 3)
        h.setSpacing(2)

        self.minus_btn = QPushButton('−')
        self.minus_btn.setObjectName('stepperBtn')
        self.minus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minus_btn.clicked.connect(lambda: self.setValue(self._value - 1))

        self.value_lbl = QLabel(str(self._value))
        self.value_lbl.setObjectName('stepperValue')
        self.value_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.plus_btn = QPushButton('+')
        self.plus_btn.setObjectName('stepperBtn')
        self.plus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus_btn.clicked.connect(lambda: self.setValue(self._value + 1))

        h.addWidget(self.minus_btn)
        h.addWidget(self.value_lbl)
        h.addWidget(self.plus_btn)
        self._sync_ui()

    def _sync_ui(self):
        self.value_lbl.setText(str(self._value))
        self.minus_btn.setEnabled(self._value > self._min)
        self.plus_btn.setEnabled(self._value < self._max)

    def value(self):
        return self._value

    def setValue(self, v):
        clamped = max(self._min, min(self._max, int(v)))
        if clamped != self._value:
            self._value = clamped
            self._sync_ui()
            self.valueChanged.emit(clamped)

    def setRange(self, lo, hi):
        self._min = int(lo)
        self._max = int(hi)
        self.setValue(self._value)


class BannerWidget(QFrame):
    """Banner frame with cover-fill scaling, smooth theme crossfade,
    theme-matched bottom vignette, subtle accent-tinted border, and pills."""

    def __init__(self, image_path, realm_name='', parent=None):
        super().__init__(parent)
        self.setObjectName('banner')
        self._current_path = image_path
        self._banner_pixmap = QPixmap(image_path)
        self._prev_pixmap = None
        self._fade = 1.0
        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setDuration(280)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.valueChanged.connect(self._on_fade)
        self._fade_anim.finished.connect(self._on_fade_done)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.addStretch()
        badge_row = QHBoxLayout()
        badge = QLabel('1,200+ Sites  •  4K Video & MP3')
        badge.setObjectName('bannerPill')
        badge_row.addWidget(badge)
        badge_row.addStretch()
        self.realm_pill = QLabel(realm_name)
        self.realm_pill.setObjectName('bannerPill')
        self.realm_pill.setVisible(bool(realm_name))
        badge_row.addWidget(self.realm_pill)
        layout.addLayout(badge_row)

    def set_banner(self, image_path, realm_name='', animate=True):
        if realm_name:
            self.realm_pill.setText(realm_name)
            self.realm_pill.setVisible(True)
        else:
            self.realm_pill.setVisible(False)
        if image_path == self._current_path and not self._banner_pixmap.isNull():
            self.update()
            return
        new_pm = QPixmap(image_path)
        if new_pm.isNull():
            self.update()
            return
        self._fade_anim.stop()
        if animate and not self._banner_pixmap.isNull():
            self._prev_pixmap = self._banner_pixmap
            self._banner_pixmap = new_pm
            self._current_path = image_path
            self._fade = 0.0
            self._fade_anim.start()
        else:
            self._prev_pixmap = None
            self._banner_pixmap = new_pm
            self._current_path = image_path
            self._fade = 1.0
            self.update()

    def _on_fade(self, val):
        self._fade = float(val)
        self.update()

    def _on_fade_done(self):
        self._prev_pixmap = None
        self._fade = 1.0
        self.update()

    def _draw_cover(self, painter, pm):
        scaled = pm.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        x = (self.width() - scaled.width()) // 2
        y = int((self.height() - scaled.height()) * 0.32)
        painter.drawPixmap(x, y, scaled)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 16, 16)
        painter.setClipPath(clip)

        if self._prev_pixmap is not None and not self._prev_pixmap.isNull() and self._fade < 1.0:
            painter.setOpacity(1.0)
            self._draw_cover(painter, self._prev_pixmap)
            painter.setOpacity(self._fade)
            if not self._banner_pixmap.isNull():
                self._draw_cover(painter, self._banner_pixmap)
            painter.setOpacity(1.0)
        elif not self._banner_pixmap.isNull():
            self._draw_cover(painter, self._banner_pixmap)

        bg = QColor(_resolve_color('bg1'))
        vignette = QLinearGradient(0, self.height() * 0.40, 0, self.height())
        vignette.setColorAt(0.0, QColor(bg.red(), bg.green(), bg.blue(), 0))
        vignette.setColorAt(1.0, QColor(bg.red(), bg.green(), bg.blue(), 210))
        painter.fillRect(self.rect(), vignette)

        painter.setClipping(False)
        acc = QColor(_resolve_color('accent1'))
        border_grad = QLinearGradient(0, 0, 0, self.height())
        border_grad.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 80))
        border_grad.setColorAt(1.0, QColor(255, 255, 255, 26))
        painter.setPen(QPen(QBrush(border_grad), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        painter.end()


# ---------------------------------------------------------------------------
# Custom toggle switch (used instead of plain checkboxes)
# ---------------------------------------------------------------------------

class ToggleSwitch(QAbstractButton):
    def __init__(self, parent=None, checked=False):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(42, 24)
        self._knob_pos = 21.0 if checked else 3.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._on_knob_moved)
        self.toggled.connect(self._animate)

    def _animate(self, checked):
        self._anim.stop()
        self._anim.setStartValue(self._knob_pos)
        self._anim.setEndValue(21.0 if checked else 3.0)
        self._anim.start()

    def _on_knob_moved(self, value):
        self._knob_pos = float(value)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        bg_hex = _resolve_color('accent1' if self.isChecked() else 'off_track')
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(bg_hex)))
        painter.drawRoundedRect(0, 0, rect.width(), rect.height(), 12, 12)
        painter.setBrush(QBrush(QColor(0, 0, 0, 40)))
        painter.drawEllipse(QRectF(self._knob_pos, 4, 18, 18))
        painter.setBrush(QBrush(QColor('#ffffff')))
        painter.drawEllipse(QRectF(self._knob_pos, 3, 18, 18))
        painter.end()


# ---------------------------------------------------------------------------
# Animated "Arcane Energy" progress bar
# ---------------------------------------------------------------------------

INDETERMINATE_PHASES = ('Fetching', 'Merging', 'Converting', 'Embedding Art', 'Processing', 'Converting...')


def _is_animated_phase(status):
    return status in ('Downloading', *INDETERMINATE_PHASES) or str(status).startswith('Playlist:')


class ArcaneProgressBar(QWidget):
    """Custom-painted progress bar with subtle arcane shimmer and phase states."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(9)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._target = 0.0
        self._display = 0.0
        self._phase = 'Queued'
        self._shimmer = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def set_progress(self, percent, immediate=False):
        val = max(0.0, min(100.0, float(percent)))
        self._target = val
        if immediate or not _is_animated_phase(self._phase):
            self._display = val
        self.update()

    def set_phase(self, status):
        self._phase = status or 'Queued'
        self._sync_timer()
        self.update()

    def _sync_timer(self):
        should_run = self.isVisible() and _is_animated_phase(self._phase)
        if should_run and not self._timer.isActive():
            self._timer.start()
        elif not should_run and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        if self._timer.isActive():
            self._timer.stop()
        super().hideEvent(event)

    def _tick(self):
        self._shimmer = (self._shimmer + 0.024) % 1.0
        diff = self._target - self._display
        if abs(diff) > 0.15:
            self._display += diff * 0.22
        else:
            self._display = self._target
        self.update()

    def paintEvent(self, event):
        w = float(self.width())
        h = float(self.height())
        if w <= 2 or h <= 2:
            return
        radius = h / 2.0
        track_rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Rounded track + subtle glass border
        track_path = QPainterPath()
        track_path.addRoundedRect(track_rect, radius, radius)
        painter.fillPath(track_path, QColor(_resolve_color('input_bg')))
        painter.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        painter.drawPath(track_path)

        painter.setClipPath(track_path)
        st = self._phase

        if st in INDETERMINATE_PHASES:
            pulse_w = max(48.0, w * 0.34)
            px = -pulse_w + (w + pulse_w) * self._shimmer
            pulse_rect = QRectF(px, 0.0, pulse_w, h)
            grad = QLinearGradient(px, 0.0, px + pulse_w, 0.0)
            c_acc = QColor(_resolve_color('accent1'))
            c_sky = QColor('#38bdf8')
            grad.setColorAt(0.0, QColor(c_sky.red(), c_sky.green(), c_sky.blue(), 0))
            grad.setColorAt(0.35, QColor(c_sky.red(), c_sky.green(), c_sky.blue(), 220))
            grad.setColorAt(0.68, QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 235))
            grad.setColorAt(1.0, QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 0))
            painter.fillRect(pulse_rect, QBrush(grad))
        elif st != 'Queued' and self._display > 0.0:
            fill_w = max(h, w * (self._display / 100.0))
            fill_rect = QRectF(0.0, 0.0, min(w, fill_w), h)
            fill_path = QPainterPath()
            fill_path.addRoundedRect(fill_rect, radius, radius)

            if st == 'Paused':
                grad = QLinearGradient(0.0, 0.0, fill_rect.width(), 0.0)
                grad.setColorAt(0.0, QColor('#f59e0b'))
                grad.setColorAt(1.0, QColor('#d97706'))
                painter.fillPath(fill_path, QBrush(grad))
            elif st == 'Completed':
                grad = QLinearGradient(0.0, 0.0, fill_rect.width(), 0.0)
                grad.setColorAt(0.0, QColor('#22c55e'))
                grad.setColorAt(1.0, QColor('#10b981'))
                painter.fillPath(fill_path, QBrush(grad))
            elif st in ('Failed', 'Cancelled'):
                painter.fillPath(fill_path, QColor(_resolve_color('danger')))
            else:
                grad = QLinearGradient(0.0, 0.0, fill_rect.width(), 0.0)
                grad.setColorAt(0.0, QColor(_resolve_color('accent1')))
                grad.setColorAt(1.0, QColor(_resolve_color('accent2')))
                painter.fillPath(fill_path, QBrush(grad))

                # Subtle arcane shimmer sweep across filled bar
                fw = fill_rect.width()
                band_w = max(28.0, min(90.0, fw * 0.42))
                sx = -band_w + (fw + band_w) * self._shimmer
                shimmer = QLinearGradient(sx, 0.0, sx + band_w, 0.0)
                shimmer.setColorAt(0.0, QColor(255, 255, 255, 0))
                shimmer.setColorAt(0.5, QColor(255, 255, 255, 110))
                shimmer.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.setClipPath(fill_path)
                painter.fillRect(QRectF(sx, 0.0, band_w, h), QBrush(shimmer))

                # Crisp leading-edge highlight
                if fw < w - 2.0:
                    tip_x = max(0.0, fw - 10.0)
                    tip = QLinearGradient(tip_x, 0.0, fw, 0.0)
                    tip.setColorAt(0.0, QColor(255, 255, 255, 0))
                    tip.setColorAt(1.0, QColor(255, 255, 255, 155))
                    painter.fillRect(QRectF(tip_x, 0.0, 10.0, h), QBrush(tip))

        painter.end()


# ---------------------------------------------------------------------------
# A single row in an Active / Completed / History list
# ---------------------------------------------------------------------------

class DownloadItemWidget(QFrame):
    def __init__(self, task, mode='active', parent=None):
        super().__init__(parent)
        self.task = task
        self.mode = mode
        self.setObjectName('downloadItem')

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        self.thumb = QLabel()
        self.thumb.setFixedSize(56, 56)
        self.thumb.setScaledContents(True)
        if task.thumb_pixmap is not None and not task.thumb_pixmap.isNull():
            self.thumb.setPixmap(_round_pixmap(task.thumb_pixmap, 56, 56, 10))
        else:
            self.thumb.setPixmap(make_placeholder_pixmap(56, 56))
        layout.addWidget(self.thumb)

        info_col = QVBoxLayout()
        info_col.setSpacing(5)
        self.title_lbl = QLabel(task.title)
        self.title_lbl.setObjectName('itemTitle')
        self.title_lbl.setWordWrap(True)
        info_col.addWidget(self.title_lbl)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)
        if mode == 'active':
            self.phase_pill = QLabel()
            self.phase_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            meta_row.addWidget(self.phase_pill)
        self.meta_lbl = QLabel(task.subtitle)
        self.meta_lbl.setObjectName('itemMeta')
        meta_row.addWidget(self.meta_lbl)
        meta_row.addStretch()
        info_col.addLayout(meta_row)

        if mode == 'active':
            self.progress = ArcaneProgressBar()
            info_col.addWidget(self.progress)
            self.telemetry_lbl = QLabel(task.telemetry_text())
            self.telemetry_lbl.setObjectName('itemMeta')
            info_col.addWidget(self.telemetry_lbl)
        layout.addLayout(info_col, 1)

        right_col = QVBoxLayout()
        right_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        right_col.setSpacing(8)

        if mode == 'active':
            self.percent_lbl = QLabel()
            self.percent_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            right_col.addWidget(self.percent_lbl)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            self.pause_btn = QPushButton()
            self.pause_btn.setObjectName('iconBtn')
            self.pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.pause_btn.clicked.connect(self._toggle_pause)
            self.cancel_btn = QPushButton()
            self.cancel_btn.setObjectName('iconBtn')
            self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            set_btn_icon(self.cancel_btn, 'x', 14, 'text')
            self.cancel_btn.clicked.connect(self.task.cancel)
            btn_row.addWidget(self.pause_btn)
            btn_row.addWidget(self.cancel_btn)
            right_col.addLayout(btn_row)

            self.progress.set_progress(task.percent, immediate=True)
            self._apply_phase_style(task.status)

            task.progress_changed.connect(self._on_progress)
            task.status_changed.connect(self._on_status)
        else:
            status_text = 'Completed' if task.status == 'Completed' else task.status
            if task.status == 'Completed':
                status_w = icon_text('circle-check', status_text, 14, '#22c55e', 'itemMeta')
            else:
                status_w = icon_text('circle-x', status_text, 14, '#ef4444', 'itemMeta')
            right_col.addWidget(status_w)
            open_btn = QPushButton(' Open')
            set_btn_icon(open_btn, 'folder-open', 14, 'text')
            open_btn.setMinimumWidth(80)
            open_btn.clicked.connect(self._open_folder)
            right_col.addWidget(open_btn)

        layout.addLayout(right_col)
        task.thumbnail_changed.connect(self._on_thumbnail)
        task.title_changed.connect(self._on_title)

    def _apply_phase_style(self, status):
        st = status or 'Queued'
        if st == 'Paused':
            pill_txt = 'Paused'
            fg, bg, bd = '#fbbf24', 'rgba(245, 158, 11, 0.16)', 'rgba(245, 158, 11, 0.42)'
            pct_color = '#fbbf24'
        elif st in INDETERMINATE_PHASES:
            pill_txt = st.rstrip('.')
            fg, bg, bd = '#7dd3fc', 'rgba(56, 189, 248, 0.15)', 'rgba(56, 189, 248, 0.40)'
            pct_color = '#38bdf8'
        elif st == 'Queued':
            pill_txt = 'Queued'
            fg = _resolve_color('muted')
            bg = 'rgba(255, 255, 255, 0.06)'
            bd = 'rgba(255, 255, 255, 0.14)'
            pct_color = fg
        elif st == 'Completed':
            pill_txt = 'Completed'
            fg, bg, bd = '#4ade80', 'rgba(34, 197, 94, 0.16)', 'rgba(34, 197, 94, 0.40)'
            pct_color = '#4ade80'
        elif st in ('Failed', 'Cancelled'):
            pill_txt = st
            fg = _resolve_color('danger')
            bg = _resolve_color('danger_soft')
            bd = fg
            pct_color = fg
        else:
            pill_txt = 'Playlist' if st.startswith('Playlist:') else 'Downloading'
            fg = _resolve_color('accent1')
            bg = _resolve_color('accent_soft')
            bd = _resolve_color('accent_border')
            pct_color = fg

        self.phase_pill.setText(pill_txt)
        self.phase_pill.setStyleSheet(
            f'color: {fg}; background-color: {bg}; border: 1px solid {bd};'
            f' border-radius: 7px; padding: 1px 7px; font-size: 10px; font-weight: 700;'
        )
        pct_text = '…' if (st == 'Fetching' and self.task.percent <= 0) else f'{int(self.task.percent)}%'
        self.percent_lbl.setText(pct_text)
        self.percent_lbl.setStyleSheet(
            f'color: {pct_color}; font-size: 13px; font-weight: 800;'
        )
        self.progress.set_phase(st)
        self.telemetry_lbl.setText(self.task.telemetry_text())
        self.pause_btn.setEnabled(st not in ('Queued', *TERMINAL_STATUSES))
        if st == 'Paused':
            set_btn_icon(self.pause_btn, 'play', 14, 'text')
        else:
            set_btn_icon(self.pause_btn, 'pause', 14, 'text')

    def _toggle_pause(self):
        if self.task.status == 'Queued' or self.task.status in TERMINAL_STATUSES:
            return
        if self.task.status == 'Paused':
            self.task.resume()
        else:
            self.task.pause()

    def _on_progress(self, percent, speed):
        self.progress.set_progress(percent)
        if self.task.status == 'Fetching' and percent <= 0:
            self.percent_lbl.setText('…')
        else:
            self.percent_lbl.setText(f'{int(percent)}%')
        self.telemetry_lbl.setText(self.task.telemetry_text())

    def _on_thumbnail(self):
        if self.task.thumb_pixmap is not None and not self.task.thumb_pixmap.isNull():
            self.thumb.setPixmap(_round_pixmap(self.task.thumb_pixmap, 56, 56, 10))

    def _on_title(self, title):
        self.title_lbl.setText(title)

    def _on_status(self, status):
        self._apply_phase_style(status)

    def _open_folder(self):
        path = self.task.save_path or os.path.expanduser('~')
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


# ---------------------------------------------------------------------------
# Supported platforms & "More..." browser dialog
# ---------------------------------------------------------------------------

FEATURED_PLATFORMS = [
    ('youtube', 'YouTube', 'https://www.youtube.com'),
    ('tiktok', 'TikTok', 'https://www.tiktok.com'),
    ('instagram', 'Instagram', 'https://www.instagram.com'),
    ('x-twitter', 'Twitter / X', 'https://x.com'),
    ('facebook', 'Facebook', 'https://www.facebook.com'),
]

EXTRA_POPULAR_PLATFORMS = [
    ('Vimeo', 'https://vimeo.com', '#1AB7EA'),
    ('Reddit', 'https://www.reddit.com', '#FF4500'),
    ('Twitch', 'https://www.twitch.tv', '#9146FF'),
    ('SoundCloud', 'https://soundcloud.com', '#FF5500'),
    ('Dailymotion', 'https://www.dailymotion.com', '#0066DC'),
    ('Pinterest', 'https://www.pinterest.com', '#E60023'),
    ('Bilibili', 'https://www.bilibili.com', '#00A1D6'),
    ('Threads', 'https://www.threads.net', '#8a93b8'),
    ('LinkedIn', 'https://www.linkedin.com', '#0A66C2'),
    ('Rumble', 'https://rumble.com', '#85C742'),
    ('Bandcamp', 'https://bandcamp.com', '#1DA0C3'),
    ('Kick', 'https://kick.com', '#53FC18'),
]

YTDLP_SUPPORTED_SITES_URL = 'https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md'

KNOWN_PLATFORM_URLS = {
    'youtube': 'https://www.youtube.com',
    'tiktok': 'https://www.tiktok.com',
    'instagram': 'https://www.instagram.com',
    'twitter': 'https://x.com',
    'x': 'https://x.com',
    'facebook': 'https://www.facebook.com',
    **{name.lower(): url for name, url, _ in EXTRA_POPULAR_PLATFORMS},
}

_ytdlp_sites_cache = None


def _color_dot_icon(hex_color, size=10):
    """Create a small antialiased filled circle icon in the given hex color."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(hex_color)))
    painter.drawEllipse(0, 0, size, size)
    painter.end()
    return QIcon(pm)


def _get_ytdlp_supported_sites():
    """Return a cached sorted list of (base_name, description, search_key)
    for all working, visible extractors in the installed yt-dlp."""
    global _ytdlp_sites_cache
    if _ytdlp_sites_cache is not None:
        return _ytdlp_sites_cache

    grouped = {}
    for ie in yt_dlp.extractor.list_extractors():
        if not ie.working():
            continue
        desc = getattr(ie, 'IE_DESC', None)
        if desc is False:
            continue
        ie_name = (getattr(ie, 'IE_NAME', '') or '').strip()
        if not ie_name or ie_name == 'generic':
            continue
        base = ie_name.split(':', 1)[0]
        is_exact = ':' not in ie_name
        clean_desc = desc.strip() if isinstance(desc, str) else ''

        entry = grouped.get(base)
        if entry is None:
            grouped[base] = {
                'desc': clean_desc,
                'exact_desc': is_exact and bool(clean_desc),
                'names': {ie_name.lower()},
            }
        else:
            entry['names'].add(ie_name.lower())
            if clean_desc:
                if is_exact and not entry['exact_desc']:
                    entry['desc'] = clean_desc
                    entry['exact_desc'] = True
                elif not entry['desc']:
                    entry['desc'] = clean_desc

    sites = []
    for base, info in grouped.items():
        desc = info['desc']
        search_parts = [base.lower()]
        if desc:
            search_parts.append(desc.lower())
        search_parts.extend(info['names'])
        sites.append((base, desc, ' '.join(search_parts)))

    sites.sort(key=lambda item: item[0].lower())
    _ytdlp_sites_cache = sites
    return _ytdlp_sites_cache


class MorePlatformsDialog(QDialog):
    """Themed dialog showing extra popular clickable platforms and a live-
    searchable list of all working sites supported by the installed yt-dlp."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Supported Platforms — WizVid')
        self.setMinimumSize(560, 580)
        self.resize(600, 620)
        self._sites = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 18)
        layout.setSpacing(14)

        header = icon_text('globe', 'More Supported Platforms', 18, 'accent1', 'sectionTitle')
        layout.addWidget(header)

        subtitle = QLabel(
            'Click a popular platform to open it in your browser, '
            'or search all sites supported by yt-dlp.'
        )
        subtitle.setObjectName('muted')
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        popular_lbl = QLabel('Popular Platforms')
        popular_lbl.setObjectName('sectionTitle')
        layout.addWidget(popular_lbl)

        popular_grid = QGridLayout()
        popular_grid.setSpacing(8)
        for i, (name, url, color) in enumerate(EXTRA_POPULAR_PLATFORMS):
            chip = QPushButton(name)
            chip.setObjectName('platformChip')
            chip.setIcon(_color_dot_icon(color, 10))
            chip.setIconSize(QSize(10, 10))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f'Open {name} ({url})')
            chip.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            popular_grid.addWidget(chip, i // 4, i % 4)
        layout.addLayout(popular_grid)

        sites_hdr = QHBoxLayout()
        sites_lbl = QLabel('All Supported Sites (yt-dlp)')
        sites_lbl.setObjectName('sectionTitle')
        sites_hdr.addWidget(sites_lbl)
        sites_hdr.addStretch()
        self.count_label = QLabel('Loading...')
        self.count_label.setObjectName('muted')
        sites_hdr.addWidget(self.count_label)
        layout.addLayout(sites_hdr)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            'Search supported sites (e.g. vimeo, reddit, twitch, bbc)...'
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._filter_sites)
        layout.addWidget(self.search_input)

        self.site_list = QListWidget()
        self.site_list.setObjectName('siteList')
        self.site_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.site_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.site_list.setUniformItemSizes(True)
        self.site_list.itemActivated.connect(self._on_site_activated)
        layout.addWidget(self.site_list, 1)

        footer = QHBoxLayout()
        full_list_btn = QPushButton(' Full yt-dlp List')
        set_btn_icon(full_list_btn, 'globe', 14, 'accent1')
        full_list_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        full_list_btn.setToolTip(YTDLP_SUPPORTED_SITES_URL)
        full_list_btn.clicked.connect(
            lambda _=False: QDesktopServices.openUrl(QUrl(YTDLP_SUPPORTED_SITES_URL))
        )
        footer.addWidget(full_list_btn)
        footer.addStretch()
        close_btn = QPushButton('Close')
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

        if _ytdlp_sites_cache is not None:
            self._load_sites()
        else:
            placeholder = QListWidgetItem('Loading supported sites from yt-dlp...')
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.site_list.addItem(placeholder)
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(0)
            timer.timeout.connect(self._load_sites)
            timer.start()

    def _load_sites(self):
        needs_cursor = _ytdlp_sites_cache is None
        if needs_cursor:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._sites = _get_ytdlp_supported_sites()
        except Exception as e:
            self._sites = []
            self.site_list.clear()
            err_item = QListWidgetItem(f'Could not load yt-dlp site list: {e}')
            err_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.site_list.addItem(err_item)
            self.count_label.setText('Error')
            return
        finally:
            if needs_cursor:
                QApplication.restoreOverrideCursor()
        self._filter_sites(self.search_input.text())

    def _filter_sites(self, query):
        tokens = query.strip().lower().split()
        if tokens:
            matches = [
                s for s in self._sites
                if all(tok in s[2] for tok in tokens)
            ]
        else:
            matches = self._sites

        self.site_list.setUpdatesEnabled(False)
        try:
            self.site_list.clear()
            for base, desc, _ in matches:
                if desc and desc.lower() != base.lower():
                    label = f'{base}  —  {desc}'
                else:
                    label = base
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, base)
                if base.lower() in KNOWN_PLATFORM_URLS:
                    item.setToolTip('Double-click or press Enter to open in browser')
                self.site_list.addItem(item)
        finally:
            self.site_list.setUpdatesEnabled(True)

        if not tokens:
            self.count_label.setText(f'{len(matches):,} sites')
        else:
            self.count_label.setText(f'{len(matches):,} of {len(self._sites):,} sites')

    def _on_site_activated(self, item):
        base = item.data(Qt.ItemDataRole.UserRole)
        if not base:
            return
        url = KNOWN_PLATFORM_URLS.get(base.lower())
        if url:
            QDesktopServices.openUrl(QUrl(url))


# ---------------------------------------------------------------------------
# Arcane full-window drag-and-drop overlay
# ---------------------------------------------------------------------------

class ArcaneDropOverlay(QWidget):
    """Translucent full-window drop overlay shown while dragging URLs over WizVid."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._urls = []
        self._subtitle = 'Drop any video or playlist link to download'
        self.hide()

    def set_urls(self, urls):
        self._urls = list(urls or [])
        n = len(self._urls)
        if n == 1:
            u = self._urls[0]
            label, _ = _detect_media_platform(u)
            short_u = u if len(u) <= 44 else f'{u[:41]}…'
            self._subtitle = f'{label}  •  {short_u}' if label else short_u
        elif n > 1:
            self._subtitle = f'{n} links detected  •  Will open in Batch Mode'
        else:
            self._subtitle = 'Drop any video or playlist link to download'
        self.update()

    def paintEvent(self, event):
        w = float(self.width())
        h = float(self.height())
        if w <= 60 or h <= 60:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        c_acc = QColor(_resolve_color('accent1'))
        c_acc2 = QColor(_resolve_color('accent2'))
        c_panel = QColor(_resolve_color('panel'))
        c_text = QColor(_resolve_color('text'))
        c_muted = QColor(_resolve_color('muted'))

        # Dark translucent backdrop
        painter.fillRect(self.rect(), QColor(8, 11, 22, 212))

        # Dashed glowing outer frame
        margin = 24.0
        frame_rect = QRectF(margin, margin, w - margin * 2.0, h - margin * 2.0)
        dash_pen = QPen(QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 195), 2.0, Qt.PenStyle.DashLine)
        dash_pen.setDashPattern([8, 6])
        painter.setPen(dash_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame_rect, 20.0, 20.0)

        # Centered arcane glass card
        cw = min(440.0, w - 80.0)
        ch = 196.0
        cx = (w - cw) / 2.0
        cy = (h - ch) / 2.0
        card_rect = QRectF(cx, cy, cw, ch)

        # Soft radial aura glow behind card
        glow_r = max(cw, ch) * 0.72
        from PyQt6.QtGui import QRadialGradient
        aura = QRadialGradient(w / 2.0, h / 2.0, glow_r)
        aura.setColorAt(0.0, QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 92))
        aura.setColorAt(0.55, QColor(c_acc2.red(), c_acc2.green(), c_acc2.blue(), 28))
        aura.setColorAt(1.0, QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(aura))
        painter.drawRect(self.rect())

        # Card body
        c_panel.setAlpha(242)
        painter.setBrush(QBrush(c_panel))
        painter.setPen(QPen(QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 165), 1.5))
        painter.drawRoundedRect(card_rect, 18.0, 18.0)

        # Circular wand-sparkles badge
        badge_size = 52.0
        bx = w / 2.0 - badge_size / 2.0
        by = cy + 26.0
        bgrad = QLinearGradient(bx, by, bx + badge_size, by + badge_size)
        bgrad.setColorAt(0.0, c_acc)
        bgrad.setColorAt(1.0, c_acc2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(bgrad))
        painter.drawEllipse(QRectF(bx, by, badge_size, badge_size))
        wand_pm = icon_pixmap('wand-sparkles', 26, '#ffffff')
        painter.drawPixmap(int(w / 2.0 - 13), int(by + 13), wand_pm)

        # Title
        n = len(self._urls)
        title_txt = f'Drop {n} Links to Queue' if n > 1 else 'Drop Link to Conjure'
        font = painter.font()
        font.setPointSize(15)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(c_text)
        painter.drawText(QRectF(cx + 20, by + 64, cw - 40, 28),
                         Qt.AlignmentFlag.AlignCenter, title_txt)

        # Subtitle (platform + elided URL or batch count)
        font.setPointSize(10)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(c_acc.red(), c_acc.green(), c_acc.blue(), 240) if n >= 1 else c_muted)
        sub_elided = painter.fontMetrics().elidedText(
            self._subtitle, Qt.TextElideMode.ElideMiddle, int(cw - 48))
        painter.drawText(QRectF(cx + 24, by + 98, cw - 48, 22),
                         Qt.AlignmentFlag.AlignCenter, sub_elided)

        # Hint line
        hint_txt = ('Release to add all links to Batch Mode' if n > 1
                    else 'Release to paste & parse automatically')
        font.setPointSize(9)
        painter.setFont(font)
        painter.setPen(c_muted)
        painter.drawText(QRectF(cx + 24, by + 124, cw - 48, 20),
                         Qt.AlignmentFlag.AlignCenter, hint_txt)

        painter.end()


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class VideoDownloader(QWidget):
    FORMAT_OPTIONS = ['MP4 (Video)', 'MP3 (Audio)']
    QUALITY_OPTIONS = ['Best', '2160p (4K)', '1440p (2K)', '1080p (Full HD)',
                        '720p (HD)', '480p (SD)', '360p']
    AUDIO_OPTIONS = ['AAC 128kbps', 'AAC 192kbps', 'AAC 256kbps', 'AAC 320kbps']

    def __init__(self):
        super().__init__()
        self.settings = QSettings('MyOrganization', 'WizVid')

        self.download_path = self.settings.value('download_path', os.path.expanduser('~'))
        self.default_format = self.settings.value('default_format', self.FORMAT_OPTIONS[0])
        self.default_quality = self.settings.value('default_quality', '1080p (Full HD)')
        self.default_audio = self.settings.value('default_audio', self.AUDIO_OPTIONS[0])
        self.auto_convert = self._bool(self.settings.value('auto_convert', True))
        self.multi_threading = self._bool(self.settings.value('multi_threading', True))
        self.embed_thumbnails = self._bool(self.settings.value('embed_thumbnails', True))
        self.notify_complete = self._bool(self.settings.value('notify_complete', True))
        self.auto_update_ytdlp = self._bool(self.settings.value('auto_update_ytdlp', True))
        self.minimize_to_tray = self._bool(self.settings.value('minimize_to_tray', False))
        self.max_concurrent = int(self.settings.value('max_concurrent', 2))
        self.keep_history = self._bool(self.settings.value('keep_history', True))
        self.history_retention = self.settings.value('history_retention', 'Never')
        self.theme_name = self.settings.value('theme_name', 'Fantasy Purple')
        if self.theme_name not in THEMES:
            self.theme_name = 'Fantasy Purple'

        self.ffmpeg_path = None
        self.current_preview = None
        self.active_tasks = []
        self.pending_tasks = []
        self.completed_tasks = []
        self.history = self._load_history()
        self.tray_icon = None
        self._cancelling_all = False
        self.ytdlp_update_thread = None
        self.ytdlp_update_worker = None
        self._ytdlp_check_running = False
        self._ytdlp_check_manual = False
        self._clipboard_url = ''
        self._dismissed_clipboard_url = ''
        self.history_filter = 'all'
        self._preview_pill_widgets = []

        self.init_ui()
        self.apply_theme(self.theme_name)
        self._prune_history_by_retention()
        self.refresh_active_list()
        self.refresh_completed_list()
        self.refresh_history_list()

        self._start_ffmpeg_setup()
        if self.auto_update_ytdlp:
            self._start_ytdlp_update_check(manual=False)
        if self.minimize_to_tray:
            self._setup_tray_icon()
        try:
            QApplication.clipboard().dataChanged.connect(self._check_clipboard)
            QTimer.singleShot(300, self._check_clipboard)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # small helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _bool(value):
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ('1', 'true', 'yes')

    @staticmethod
    def _short_path(path, limit=30):
        if len(path) <= limit:
            return path
        return f'{path[:12]}...{path[-14:]}'

    def _log(self, message):
        print(message)

    def _load_history(self):
        raw = self.settings.value('history_json', '[]')
        try:
            return json.loads(raw)
        except Exception:
            return []

    def _save_history(self):
        self.settings.setValue('history_json', json.dumps(self.history))

    def _prune_history_by_retention(self):
        if self.history_retention == 'Never' or not self.history:
            return
        days_map = {'After 7 days': 7, 'After 30 days': 30, 'After 90 days': 90}
        days = days_map.get(self.history_retention)
        if not days:
            return
        cutoff = time.time() - days * 86400
        kept = []
        removed = []
        for entry in self.history:
            try:
                ts = time.mktime(time.strptime(entry.get('date', ''), '%Y-%m-%d %H:%M'))
            except Exception:
                ts = time.time()
            if ts >= cutoff:
                kept.append(entry)
            else:
                removed.append(entry)
        if removed:
            for entry in removed:
                _cleanup_cached_thumb(entry.get('thumb'))
            self.history = kept
            self._save_history()

    # ------------------------------------------------------------------
    # ffmpeg / yt-dlp background setup
    # ------------------------------------------------------------------

    def _start_ffmpeg_setup(self):
        self.ffmpeg_thread = QThread()
        self.ffmpeg_worker = FfmpegSetupWorker()
        self.ffmpeg_worker.moveToThread(self.ffmpeg_thread)
        self.ffmpeg_thread.started.connect(self.ffmpeg_worker.run)
        self.ffmpeg_worker.status.connect(self._log)
        self.ffmpeg_worker.finished.connect(self._on_ffmpeg_ready)
        self.ffmpeg_worker.finished.connect(self.ffmpeg_thread.quit)
        self.ffmpeg_thread.finished.connect(self.ffmpeg_worker.deleteLater)
        self.ffmpeg_thread.finished.connect(self.ffmpeg_thread.deleteLater)
        self.ffmpeg_thread.start()

    def _on_ffmpeg_ready(self, path):
        if path:
            self.ffmpeg_path = path
        else:
            self._log('ffmpeg could not be found or downloaded; '
                       'audio extraction/merging may not work.')

    def _start_ytdlp_update_check(self, manual=False):
        if self._ytdlp_check_running:
            if manual:
                self._ytdlp_check_manual = True
            return

        self._ytdlp_check_running = True
        self._ytdlp_check_manual = bool(manual)
        if hasattr(self, 'check_update_btn'):
            self.check_update_btn.setEnabled(False)
            self.check_update_btn.setText(' Checking...')
        if hasattr(self, 'ytdlp_status_label'):
            self.ytdlp_status_label.setText('Checking for yt-dlp updates...')

        thread = QThread()
        worker = YtDlpUpdateWorker()
        self.ytdlp_update_thread = thread
        self.ytdlp_update_worker = worker
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.status.connect(self._on_ytdlp_status)
        worker.update_found.connect(self._on_ytdlp_update_found)
        worker.up_to_date.connect(self._on_ytdlp_up_to_date)
        worker.update_done.connect(self._on_ytdlp_update_done)
        worker.update_failed.connect(self._on_ytdlp_update_failed)

        worker.update_done.connect(thread.quit)
        worker.update_failed.connect(thread.quit)
        worker.up_to_date.connect(thread.quit)
        thread.finished.connect(
            lambda t=thread, w=worker: self._on_ytdlp_check_finished(t, w))
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_ytdlp_status(self, message):
        self._log(message)
        if hasattr(self, 'ytdlp_status_label'):
            self.ytdlp_status_label.setText(message)

    def _on_ytdlp_update_found(self, current, latest):
        self._log(f'yt-dlp update found: {current} -> {latest}')
        if hasattr(self, 'check_update_btn'):
            self.check_update_btn.setText(' Updating...')
        if hasattr(self, 'ytdlp_status_label'):
            self.ytdlp_status_label.setText(
                f'Updating yt-dlp {current} -> {latest}...')

    def _on_ytdlp_up_to_date(self, version):
        self._log(f'yt-dlp {version} is up to date.')
        if hasattr(self, 'ytdlp_status_label'):
            self.ytdlp_status_label.setText(f'yt-dlp v{version} is up to date.')
        if self._ytdlp_check_manual:
            QMessageBox.information(
                self, 'yt-dlp Up to Date',
                f'yt-dlp ({version}) is already up to date.')

    def _on_ytdlp_update_done(self, new_version):
        if hasattr(self, 'ytdlp_status_label'):
            self.ytdlp_status_label.setText(
                f'yt-dlp updated to v{new_version} (restart WizVid to apply).')
        QMessageBox.information(
            self, 'yt-dlp Updated',
            f'yt-dlp has been updated to version {new_version}.\n'
            'Please restart WizVid to use the new version.')

    def _on_ytdlp_update_failed(self, err):
        self._log(f'yt-dlp update check failed: {err}')
        if hasattr(self, 'ytdlp_status_label'):
            first_line = str(err).strip().splitlines()[0] if str(err).strip() else 'Unknown error'
            if len(first_line) > 120:
                first_line = first_line[:117] + '...'
            self.ytdlp_status_label.setText(f'yt-dlp update check failed: {first_line}')
        if self._ytdlp_check_manual:
            QMessageBox.warning(
                self, 'yt-dlp Update Failed',
                f'Could not check or update yt-dlp:\n\n{err}')

    def _on_ytdlp_check_finished(self, thread, worker):
        self._ytdlp_check_running = False
        self._ytdlp_check_manual = False
        if self.ytdlp_update_thread is thread:
            self.ytdlp_update_thread = None
        if self.ytdlp_update_worker is worker:
            self.ytdlp_update_worker = None
        if hasattr(self, 'check_update_btn'):
            self.check_update_btn.setEnabled(True)
            self.check_update_btn.setText(' Check for yt-dlp Updates')

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def init_ui(self):
        self.setWindowTitle('WizVid \u2014 Fantasy Downloader')
        self.setWindowIcon(app_icon())
        self.setGeometry(200, 60, 1320, 840)
        self.setMinimumSize(1080, 680)
        self.setObjectName('root')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root_layout.addLayout(body)

        body.addWidget(self.build_sidebar())

        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)

        self.home_page = self.build_home_page()
        self.history_page = self.build_history_page()
        self.settings_page = self.build_settings_page()

        self.stack.addWidget(self.home_page)
        self.stack.addWidget(self.history_page)
        self.stack.addWidget(self.settings_page)
        self.drop_overlay = ArcaneDropOverlay(self)
        self.drop_overlay.setGeometry(self.rect())

    def build_sidebar(self):
        sidebar = QWidget()
        sidebar.setObjectName('sidebar')
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sidebar.setFixedWidth(220)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 22, 16, 20)
        layout.setSpacing(6)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(10)
        logo_icon = QLabel()
        logo_icon.setProperty('wiz_logo', 34)
        logo_icon.setPixmap(logo_pixmap(34))
        logo_row.addWidget(logo_icon)
        logo_text = QVBoxLayout()
        logo_text.setSpacing(0)
        self.logo_title_lbl = QLabel(
            f'Wiz<span style="color:{CURRENT_THEME["accent1"]};">Vid</span>')
        self.logo_title_lbl.setObjectName('logoTitle')
        subtitle = QLabel('FANTASY DOWNLOADER')
        subtitle.setObjectName('logoSubtitle')
        logo_text.addWidget(self.logo_title_lbl)
        logo_text.addWidget(subtitle)
        logo_row.addLayout(logo_text)
        logo_row.addStretch()
        layout.addLayout(logo_row)
        layout.addSpacing(26)

        self.nav_buttons = {}
        nav_items = [
            ('home', 'house', 'Home'),
            ('history', 'history', 'History'),
            ('settings', 'settings', 'Settings'),
        ]
        for key, icon_name, label in nav_items:
            btn = QPushButton(f'  {label}')
            btn.setObjectName('navButton')
            btn.setFixedHeight(42)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            set_btn_icon(btn, icon_name, 17, 'muted', checked_color='accent1')
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, k=key: self.switch_page(k))
            layout.addWidget(btn)
            self.nav_buttons[key] = btn
        self.nav_buttons['home'].setChecked(True)

        layout.addStretch()
        div = QFrame()
        div.setObjectName('divider')
        layout.addWidget(div)
        layout.addSpacing(10)
        quote = QLabel('"Better Videos.\nBigger Dreams."')
        quote.setObjectName('muted')
        quote.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(quote)
        layout.addSpacing(4)
        ver_row = QHBoxLayout()
        ver_row.addStretch()
        version = QLabel(f'v{APP_VERSION}')
        version.setObjectName('versionPill')
        ver_row.addWidget(version)
        ver_row.addStretch()
        layout.addLayout(ver_row)

        return sidebar

    def switch_page(self, key):
        pages = {'home': 0, 'history': 1, 'settings': 2}
        for k, btn in self.nav_buttons.items():
            btn.setChecked(k == key)
        self.stack.setCurrentIndex(pages[key])

    # -- shared small builders -----------------------------------------

    def _make_empty_state(self, icon_name, title, subtitle):
        box = QFrame()
        box.setObjectName('emptyState')
        v = QVBoxLayout(box)
        v.setContentsMargins(20, 28, 20, 28)
        v.setSpacing(8)
        badge_row = QHBoxLayout()
        badge_row.addStretch()
        badge = QLabel()
        badge.setObjectName('emptyIconBadge')
        badge.setFixedSize(44, 44)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setProperty('wiz_icon', icon_name)
        badge.setProperty('wiz_icon_size', 20)
        badge.setProperty('wiz_icon_color', 'accent1')
        apply_widget_icon(badge)
        badge_row.addWidget(badge)
        badge_row.addStretch()
        v.addLayout(badge_row)
        t_lbl = QLabel(title)
        t_lbl.setObjectName('itemTitle')
        t_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(t_lbl)
        if subtitle:
            s_lbl = QLabel(subtitle)
            s_lbl.setObjectName('muted')
            s_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            s_lbl.setWordWrap(True)
            v.addWidget(s_lbl)
        return box

    def _make_list_container(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(200)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 2, 0, 0)
        v.setSpacing(10)
        v.addStretch()
        scroll.setWidget(inner)
        return scroll, v

    def _rebuild_list(self, layout, tasks, mode, empty_title, empty_subtitle=''):
        while layout.count() > 1:
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        if not tasks:
            icon_name = 'inbox' if mode == 'active' else 'circle-check'
            layout.insertWidget(0, self._make_empty_state(icon_name, empty_title, empty_subtitle))
        else:
            for i, task in enumerate(tasks):
                layout.insertWidget(i, DownloadItemWidget(task, mode))

    def _toggle_row(self, title, subtitle, toggle_widget):
        row = QHBoxLayout()
        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet('font-weight: 600; font-size: 13px;')
        sub_lbl = QLabel(subtitle)
        sub_lbl.setObjectName('itemMeta')
        text_col.addWidget(title_lbl)
        text_col.addWidget(sub_lbl)
        row.addLayout(text_col, 1)
        row.addWidget(toggle_widget)
        return row

    # ------------------------------------------------------------------
    # Home page
    # ------------------------------------------------------------------

    def build_home_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 20, 24, 20)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(18)

        banner_path, realm_name = _resolve_banner_path(self.theme_name)
        self.home_banner = BannerWidget(banner_path, realm_name)
        self.home_banner.setFixedHeight(148)
        layout.addWidget(self.home_banner)

        columns = QHBoxLayout()
        columns.setSpacing(18)
        layout.addLayout(columns)

        left_col = QVBoxLayout()
        left_col.setSpacing(16)
        columns.addLayout(left_col, 5)

        # Hero download card ------------------------------------------------
        hero = QFrame()
        hero.setObjectName('heroCard')
        hc = QVBoxLayout(hero)
        hc.setContentsMargins(18, 18, 18, 18)
        hc.setSpacing(14)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_input = QLineEdit()
        self.url_input.setObjectName('urlInput')
        self.url_input.setPlaceholderText('Paste video or playlist URL here...')
        self.url_input.setFixedHeight(46)
        self.url_input.setTextMargins(36, 0, 10, 0)
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setAcceptDrops(False)
        self.url_input.returnPressed.connect(self.parse_url)
        url_icon = QLabel(self.url_input)
        url_icon.setProperty('wiz_icon', 'link')
        url_icon.setProperty('wiz_icon_size', 16)
        url_icon.setProperty('wiz_icon_color', 'muted')
        apply_widget_icon(url_icon)
        url_icon.move(13, (46 - 16) // 2)
        url_icon.show()
        url_row.addWidget(self.url_input, 1)

        self.batch_header_lbl = QLabel('Batch Mode — paste one URL per line')
        self.batch_header_lbl.setObjectName('fieldLabel')
        self.batch_header_lbl.setVisible(False)
        url_row.addWidget(self.batch_header_lbl, 1)

        self.parse_btn = QPushButton(' Parse')
        self.parse_btn.setObjectName('secondaryAccentBtn')
        set_btn_icon(self.parse_btn, 'sparkles', 15, 'accent1')
        self.parse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.parse_btn.setFixedHeight(46)
        self.parse_btn.setFixedWidth(114)
        self.parse_btn.clicked.connect(self.parse_url)
        url_row.addWidget(self.parse_btn)

        self.batch_toggle_btn = QPushButton(' Batch')
        self.batch_toggle_btn.setObjectName('batchBtn')
        self.batch_toggle_btn.setCheckable(True)
        self.batch_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batch_toggle_btn.setFixedHeight(46)
        self.batch_toggle_btn.setToolTip('Toggle multi-URL batch mode (one link per line)')
        set_btn_icon(self.batch_toggle_btn, 'layers', 15, 'muted', checked_color='accent1')
        self.batch_toggle_btn.toggled.connect(self._toggle_batch_mode)
        url_row.addWidget(self.batch_toggle_btn)
        hc.addLayout(url_row)

        self.clipboard_chip = QFrame()
        self.clipboard_chip.setObjectName('clipboardChip')
        self.clipboard_chip.setVisible(False)
        chip_row = QHBoxLayout(self.clipboard_chip)
        chip_row.setContentsMargins(10, 7, 8, 7)
        chip_row.setSpacing(8)
        self.clip_icon = QLabel()
        self.clip_icon.setFixedSize(16, 16)
        self.clip_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip_row.addWidget(self.clip_icon)
        self.clip_title = QLabel()
        self.clip_title.setStyleSheet('font-size: 12px; font-weight: 700;')
        chip_row.addWidget(self.clip_title)
        self.clip_url_lbl = QLabel()
        self.clip_url_lbl.setObjectName('itemMeta')
        self.clip_url_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.clip_url_lbl.setMinimumWidth(0)
        chip_row.addWidget(self.clip_url_lbl, 1)
        self.clip_action_btn = QPushButton('Paste && Parse')
        self.clip_action_btn.setObjectName('chipActionBtn')
        self.clip_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clip_action_btn.clicked.connect(self._apply_clipboard_url)
        chip_row.addWidget(self.clip_action_btn)
        self.clip_close_btn = QPushButton()
        self.clip_close_btn.setObjectName('chipCloseBtn')
        self.clip_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clip_close_btn.setToolTip('Dismiss clipboard suggestion')
        set_btn_icon(self.clip_close_btn, 'x', 13, 'muted')
        self.clip_close_btn.clicked.connect(self._dismiss_clipboard_chip)
        chip_row.addWidget(self.clip_close_btn)
        hc.addWidget(self.clipboard_chip)

        self.batch_input = QTextEdit()
        self.batch_input.setPlaceholderText(
            'Paste multiple video or playlist URLs, one per line...')
        self.batch_input.setFixedHeight(92)
        self.batch_input.setAcceptDrops(False)
        self.batch_input.setVisible(False)
        hc.addWidget(self.batch_input)

        self.preview_card = QFrame()
        self.preview_card.setObjectName('previewCard')
        self.preview_card.setVisible(False)
        pc_outer = QVBoxLayout(self.preview_card)
        pc_outer.setContentsMargins(12, 12, 12, 12)
        pc_outer.setSpacing(10)

        pc_top = QHBoxLayout()
        pc_top.setSpacing(14)
        self.preview_thumb = QLabel()
        self.preview_thumb.setFixedSize(150, 88)
        pc_top.addWidget(self.preview_thumb)
        pc_text = QVBoxLayout()
        pc_text.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.preview_title = QLabel('')
        self.preview_title.setObjectName('itemTitle')
        self.preview_title.setWordWrap(True)
        title_row.addWidget(self.preview_title, 1)
        self.preview_playlist_badge = QLabel('')
        self.preview_playlist_badge.setObjectName('playlistBadge')
        self.preview_playlist_badge.setVisible(False)
        title_row.addWidget(self.preview_playlist_badge, 0, Qt.AlignmentFlag.AlignTop)
        pc_text.addLayout(title_row)
        self.preview_meta = QLabel('')
        self.preview_meta.setObjectName('itemMeta')
        self.preview_desc = QLabel('')
        self.preview_desc.setObjectName('muted')
        self.preview_desc.setWordWrap(True)
        pc_text.addWidget(self.preview_meta)
        pc_text.addWidget(self.preview_desc)
        pc_top.addLayout(pc_text, 1)
        self.preview_close_btn = QPushButton()
        self.preview_close_btn.setObjectName('iconBtn')
        self.preview_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_close_btn.setToolTip('Dismiss preview')
        set_btn_icon(self.preview_close_btn, 'x', 13, 'muted')
        self.preview_close_btn.clicked.connect(self._dismiss_preview)
        pc_top.addWidget(self.preview_close_btn, 0, Qt.AlignmentFlag.AlignTop)
        pc_outer.addLayout(pc_top)

        self.preview_pills_wrap = QWidget()
        self.preview_pills_layout = QHBoxLayout(self.preview_pills_wrap)
        self.preview_pills_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_pills_layout.setSpacing(6)
        self.preview_pills_layout.addStretch()
        self.preview_pills_wrap.setVisible(False)
        pc_outer.addWidget(self.preview_pills_wrap)
        hc.addWidget(self.preview_card)

        # Compact single-row controls: Format segment | Quality/Bitrate | Save to
        controls_row = QHBoxLayout()
        controls_row.setSpacing(12)

        fmt_col = QVBoxLayout()
        fmt_col.setSpacing(5)
        fmt_lbl = QLabel('Format')
        fmt_lbl.setObjectName('fieldLabel')
        fmt_col.addWidget(fmt_lbl)
        seg_track = QFrame()
        seg_track.setObjectName('segmentTrack')
        seg_track.setFixedHeight(38)
        seg_h = QHBoxLayout(seg_track)
        seg_h.setContentsMargins(3, 3, 3, 3)
        seg_h.setSpacing(2)
        is_video = self.default_format.startswith('MP4')
        self.video_mode_btn = QPushButton('Video (MP4)')
        self.video_mode_btn.setObjectName('segmentBtn')
        self.video_mode_btn.setCheckable(True)
        self.video_mode_btn.setChecked(is_video)
        self.video_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.video_mode_btn.clicked.connect(
            lambda: self._on_settings_format_changed(self.FORMAT_OPTIONS[0]))
        self.audio_mode_btn = QPushButton('Audio (MP3)')
        self.audio_mode_btn.setObjectName('segmentBtn')
        self.audio_mode_btn.setCheckable(True)
        self.audio_mode_btn.setChecked(not is_video)
        self.audio_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.audio_mode_btn.clicked.connect(
            lambda: self._on_settings_format_changed(self.FORMAT_OPTIONS[1]))
        seg_h.addWidget(self.video_mode_btn)
        seg_h.addWidget(self.audio_mode_btn)
        fmt_col.addWidget(seg_track)
        controls_row.addLayout(fmt_col)

        qual_col = QVBoxLayout()
        qual_col.setSpacing(5)
        self.home_quality_label = QLabel('Quality' if is_video else 'Audio Bitrate')
        self.home_quality_label.setObjectName('fieldLabel')
        qual_col.addWidget(self.home_quality_label)
        self.quality_combo = ModernComboBox()
        self.quality_combo.addItems(self.QUALITY_OPTIONS)
        idx = self.quality_combo.findText(self.default_quality)
        if idx != -1:
            self.quality_combo.setCurrentIndex(idx)
        self.quality_combo.currentTextChanged.connect(self._on_settings_quality_changed)
        self.quality_combo.setVisible(is_video)
        self.audio_combo = ModernComboBox()
        self.audio_combo.addItems(self.AUDIO_OPTIONS)
        idx = self.audio_combo.findText(self.default_audio)
        if idx != -1:
            self.audio_combo.setCurrentIndex(idx)
        self.audio_combo.currentTextChanged.connect(self._on_settings_audio_changed)
        self.audio_combo.setVisible(not is_video)
        qual_col.addWidget(self.quality_combo)
        qual_col.addWidget(self.audio_combo)
        controls_row.addLayout(qual_col, 1)

        save_col = QVBoxLayout()
        save_col.setSpacing(5)
        save_lbl = QLabel('Save to')
        save_lbl.setObjectName('fieldLabel')
        save_col.addWidget(save_lbl)
        self.path_btn = ElidedPathButton(self.download_path)
        self.path_btn.setObjectName('folderPill')
        set_btn_icon(self.path_btn, 'folder-open', 14, 'muted')
        self.path_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.path_btn.clicked.connect(self.select_folder)
        save_col.addWidget(self.path_btn)
        controls_row.addLayout(save_col, 1)

        hc.addLayout(controls_row)

        self.download_btn = QPushButton('  Download Now')
        self.download_btn.setObjectName('primaryBtn')
        set_btn_icon(self.download_btn, 'download', 17, '#ffffff')
        self.download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_btn.setFixedHeight(46)
        self.download_btn.clicked.connect(self.start_download_from_home)
        hc.addWidget(self.download_btn)

        left_col.addWidget(hero)

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(6)
        self.active_tab_btn = QPushButton('Active Downloads')
        self.active_tab_btn.setObjectName('tabBtn')
        self.active_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.active_tab_btn.setCheckable(True)
        self.active_tab_btn.setChecked(True)
        self.completed_tab_btn = QPushButton('Completed')
        self.completed_tab_btn.setObjectName('tabBtn')
        self.completed_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.completed_tab_btn.setCheckable(True)
        self.active_tab_btn.clicked.connect(lambda: self._select_home_tab('active'))
        self.completed_tab_btn.clicked.connect(lambda: self._select_home_tab('completed'))
        tabs_row.addWidget(self.active_tab_btn)
        tabs_row.addWidget(self.completed_tab_btn)
        tabs_row.addStretch()
        clear_all_btn = QPushButton(' Clear All')
        clear_all_btn.setObjectName('dangerBtn')
        clear_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_btn_icon(clear_all_btn, 'trash', 14, 'danger')
        clear_all_btn.clicked.connect(self.clear_home_tab)
        tabs_row.addWidget(clear_all_btn)
        left_col.addLayout(tabs_row)

        self.home_list_stack = QStackedWidget()
        self.home_active_container, self.home_active_layout = self._make_list_container()
        self.home_completed_container, self.home_completed_layout = self._make_list_container()
        self.home_list_stack.addWidget(self.home_active_container)
        self.home_list_stack.addWidget(self.home_completed_container)
        left_col.addWidget(self.home_list_stack)

        right_col = QVBoxLayout()
        right_col.setSpacing(16)
        columns.addLayout(right_col, 3)
        right_col.addWidget(self.build_platforms_panel())
        right_col.addWidget(self.build_session_stats_panel())
        right_col.addStretch()

        layout.addStretch()
        return page

    def build_platforms_panel(self):
        panel = QFrame()
        panel.setObjectName('panel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        title = icon_text('globe', 'Supported Platforms', 17, 'accent1', 'panelTitle')
        layout.addWidget(title)
        grid = QGridLayout()
        grid.setSpacing(10)
        platforms = list(FEATURED_PLATFORMS) + [('ellipsis', 'More...', None)]
        for i, (icon_name, name, url) in enumerate(platforms):
            btn = QToolButton()
            btn.setObjectName('platformTile')
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setText(name)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            btn.setProperty('wiz_icon', icon_name)
            btn.setProperty('wiz_icon_size', 22)
            if icon_name == 'ellipsis':
                btn.setProperty('wiz_icon_color', 'muted')
            elif icon_name in ('tiktok', 'x-twitter'):
                btn.setProperty('wiz_icon_color', 'text')
            apply_widget_icon(btn)
            if url:
                btn.setToolTip(f'Open {name} ({url})')
                btn.clicked.connect(lambda _=False, u=url: self._open_external_url(u))
            else:
                btn.setToolTip('Browse more platforms & search all yt-dlp supported sites')
                btn.clicked.connect(self.open_more_platforms_dialog)
            grid.addWidget(btn, i // 3, i % 3)
        layout.addLayout(grid)
        return panel

    def _open_external_url(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def open_more_platforms_dialog(self):
        dlg = MorePlatformsDialog(self)
        dlg.exec()

    def _make_stat_tile(self, value_text, label_text, value_obj_name='statValue'):
        tile = QFrame()
        tile.setObjectName('statTile')
        v = QVBoxLayout(tile)
        v.setContentsMargins(10, 12, 10, 12)
        v.setSpacing(2)
        val_lbl = QLabel(value_text)
        val_lbl.setObjectName(value_obj_name)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cap_lbl = QLabel(label_text)
        cap_lbl.setObjectName('itemMeta')
        cap_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(val_lbl)
        v.addWidget(cap_lbl)
        return tile, val_lbl

    def build_session_stats_panel(self):
        panel = QFrame()
        panel.setObjectName('panel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        title = icon_text('zap', 'Session Overview', 16, 'accent1', 'panelTitle')
        layout.addWidget(title)

        grid = QGridLayout()
        grid.setSpacing(10)
        t_active, self.stat_active_lbl = self._make_stat_tile(
            str(len(self.active_tasks)), 'Active', 'statValueAccent')
        t_done, self.stat_completed_lbl = self._make_stat_tile(
            str(len(self.completed_tasks)), 'Completed', 'statValueSuccess')
        t_hist, self.stat_history_lbl = self._make_stat_tile(
            str(len(self.history)), 'Saved Total', 'statValue')
        t_par, self.stat_parallel_lbl = self._make_stat_tile(
            str(self.max_concurrent), 'Max Parallel', 'statValue')
        grid.addWidget(t_active, 0, 0)
        grid.addWidget(t_done, 0, 1)
        grid.addWidget(t_hist, 1, 0)
        grid.addWidget(t_par, 1, 1)
        layout.addLayout(grid)

        engine_btn = QPushButton(' Engine && App Settings')
        engine_btn.setObjectName('subtleLinkBtn')
        engine_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_btn_icon(engine_btn, 'settings', 13, 'muted')
        engine_btn.clicked.connect(lambda: self.switch_page('settings'))
        layout.addWidget(engine_btn)

        return panel

    def _update_session_stats(self):
        if hasattr(self, 'stat_active_lbl'):
            self.stat_active_lbl.setText(str(len(self.active_tasks)))
        if hasattr(self, 'stat_completed_lbl'):
            self.stat_completed_lbl.setText(str(len(self.completed_tasks)))
        if hasattr(self, 'stat_history_lbl'):
            self.stat_history_lbl.setText(str(len(self.history)))
        if hasattr(self, 'stat_parallel_lbl'):
            self.stat_parallel_lbl.setText(str(self.max_concurrent))

    def _toggle_batch_mode(self, checked):
        if checked:
            single = self.url_input.text().strip()
            if single and not self.batch_input.toPlainText().strip():
                self.batch_input.setPlainText(single)
                self.url_input.clear()
            self.url_input.setVisible(False)
            self.parse_btn.setVisible(False)
            self.preview_card.setVisible(False)
            self.batch_header_lbl.setVisible(True)
            self.batch_input.setVisible(True)
            self.batch_input.setFocus()
            self.download_btn.setText('  Queue && Download All')
            if hasattr(self, 'clip_action_btn'):
                self.clip_action_btn.setText('Add to Batch')
        else:
            lines = [u.strip() for u in self.batch_input.toPlainText().splitlines() if u.strip()]
            if len(lines) == 1 and not self.url_input.text().strip():
                self.url_input.setText(lines[0])
                self.batch_input.clear()
            self.batch_header_lbl.setVisible(False)
            self.batch_input.setVisible(False)
            self.url_input.setVisible(True)
            self.parse_btn.setVisible(True)
            self.url_input.setFocus()
            self.download_btn.setText('  Download Now')
            if hasattr(self, 'clip_action_btn'):
                self.clip_action_btn.setText('Paste && Parse')

    def _select_home_tab(self, which):
        self.active_tab_btn.setChecked(which == 'active')
        self.completed_tab_btn.setChecked(which == 'completed')
        self.home_list_stack.setCurrentIndex(0 if which == 'active' else 1)

    def clear_home_tab(self):
        if self.active_tab_btn.isChecked():
            if not self.active_tasks:
                return
            resp = QMessageBox.question(
                self, 'Cancel All Downloads?',
                f'This will cancel all {len(self.active_tasks)} active download(s). Continue?')
            if resp == QMessageBox.StandardButton.Yes:
                self._cancel_all_downloads()
        else:
            self.completed_tasks.clear()
            self.refresh_completed_list()

    def _cancel_all_downloads(self, wait=False):
        self._cancelling_all = True
        try:
            for task in list(self.active_tasks):
                task.cancel()
        finally:
            self._cancelling_all = False
        if wait:
            for task in list(self.active_tasks):
                thread = task.thread
                if thread is not None:
                    try:
                        thread.wait(3000)
                    except RuntimeError:
                        pass

    # ------------------------------------------------------------------
    # Drag-and-drop URL overlay & smart clipboard chip
    # ------------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'drop_overlay') and self.drop_overlay is not None:
            self.drop_overlay.setGeometry(self.rect())
        if hasattr(self, 'clipboard_chip') and self.clipboard_chip.isVisible():
            self._update_clipboard_url_elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            if hasattr(self, 'clipboard_chip'):
                self._check_clipboard()

    def dragEnterEvent(self, event):
        urls = _extract_urls_from_mime(event.mimeData())
        if urls:
            event.acceptProposedAction()
            if hasattr(self, 'drop_overlay'):
                self.drop_overlay.set_urls(urls)
                self.drop_overlay.setGeometry(self.rect())
                self.drop_overlay.raise_()
                self.drop_overlay.show()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        urls = _extract_urls_from_mime(event.mimeData())
        if urls:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        if hasattr(self, 'drop_overlay'):
            self.drop_overlay.hide()
        event.accept()

    def dropEvent(self, event):
        if hasattr(self, 'drop_overlay'):
            self.drop_overlay.hide()
        urls = _extract_urls_from_mime(event.mimeData())
        if not urls:
            event.ignore()
            return
        event.acceptProposedAction()
        self._handle_dropped_urls(urls)

    def _handle_dropped_urls(self, urls):
        urls = [u.strip() for u in (urls or []) if u and u.strip()]
        if not urls:
            return
        self.switch_page('home')
        if len(urls) == 1 and not self.batch_toggle_btn.isChecked():
            url = urls[0]
            self.url_input.setText(url)
            self._dismissed_clipboard_url = url
            self.clipboard_chip.setVisible(False)
            if self.parse_btn.isEnabled():
                self.parse_url()
        else:
            if len(urls) > 1 and not self.batch_toggle_btn.isChecked():
                self.batch_toggle_btn.setChecked(True)
            existing = [u.strip() for u in self.batch_input.toPlainText().splitlines() if u.strip()]
            seen = set(existing)
            added = False
            for u in urls:
                if u not in seen:
                    existing.append(u)
                    seen.add(u)
                    added = True
            if added:
                self.batch_input.setPlainText('\n'.join(existing))
            if self._clipboard_url in seen:
                self._dismissed_clipboard_url = self._clipboard_url
                self.clipboard_chip.setVisible(False)

    def _update_clipboard_url_elide(self):
        if not self._clipboard_url or not hasattr(self, 'clip_url_lbl'):
            return
        avail = self.clip_url_lbl.width() - 4
        if avail > 40:
            txt = self.clip_url_lbl.fontMetrics().elidedText(
                self._clipboard_url, Qt.TextElideMode.ElideMiddle, avail)
        else:
            u = self._clipboard_url
            txt = u if len(u) <= 44 else f'{u[:22]}…{u[-18:]}'
        self.clip_url_lbl.setText(txt)

    def _check_clipboard(self):
        if not hasattr(self, 'clipboard_chip'):
            return
        try:
            text = QApplication.clipboard().text() or ''
        except Exception:
            return
        urls = _extract_urls_from_text(text)
        if not urls:
            self.clipboard_chip.setVisible(False)
            return
        url = urls[0]
        if not _is_clipboard_media_url(url) or url == self._dismissed_clipboard_url:
            self.clipboard_chip.setVisible(False)
            return
        if self.url_input.text().strip() == url:
            self.clipboard_chip.setVisible(False)
            return
        existing_batch = {u.strip() for u in self.batch_input.toPlainText().splitlines() if u.strip()}
        if url in existing_batch:
            self.clipboard_chip.setVisible(False)
            return
        if self.current_preview and self.current_preview.get('webpage_url') == url:
            self.clipboard_chip.setVisible(False)
            return

        self._clipboard_url = url
        label, icon_name = _detect_media_platform(url)
        label = label or 'Video'
        icon_name = icon_name or 'link'
        self.clip_icon.setProperty('wiz_icon', icon_name)
        self.clip_icon.setProperty('wiz_icon_size', 15)
        if icon_name in ('tiktok', 'x-twitter'):
            self.clip_icon.setProperty('wiz_icon_color', 'text')
        elif icon_name in ('globe', 'link'):
            self.clip_icon.setProperty('wiz_icon_color', 'accent1')
        else:
            self.clip_icon.setProperty('wiz_icon_color', None)
        apply_widget_icon(self.clip_icon)
        self.clip_title.setText(f'{label} link in clipboard')
        self.clip_url_lbl.setToolTip(url)
        self.clip_action_btn.setText(
            'Add to Batch' if self.batch_toggle_btn.isChecked() else 'Paste && Parse')
        self.clipboard_chip.setVisible(True)
        self._update_clipboard_url_elide()

    def _apply_clipboard_url(self):
        url = self._clipboard_url
        if not url:
            self.clipboard_chip.setVisible(False)
            return
        self._dismissed_clipboard_url = url
        self.clipboard_chip.setVisible(False)
        if self.batch_toggle_btn.isChecked():
            existing = [u.strip() for u in self.batch_input.toPlainText().splitlines() if u.strip()]
            if url not in existing:
                existing.append(url)
                self.batch_input.setPlainText('\n'.join(existing))
        else:
            self.url_input.setText(url)
            if self.parse_btn.isEnabled():
                self.parse_url()

    def _dismiss_clipboard_chip(self):
        if self._clipboard_url:
            self._dismissed_clipboard_url = self._clipboard_url
        self.clipboard_chip.setVisible(False)

    # ------------------------------------------------------------------
    # Preview / download actions (Home)
    # ------------------------------------------------------------------

    def parse_url(self):
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, 'Input Needed', 'Please paste a video URL first!')
            return
        self.parse_btn.setEnabled(False)
        self.parse_btn.setText('Parsing...')
        self.preview_thread = QThread()
        self.preview_worker = PreviewWorker(url)
        self.preview_worker.moveToThread(self.preview_thread)
        self.preview_thread.started.connect(self.preview_worker.run)
        self.preview_worker.preview_ready.connect(self._on_preview_ready)
        self.preview_worker.error_signal.connect(self._on_preview_error)
        self.preview_worker.preview_ready.connect(self.preview_thread.quit)
        self.preview_worker.error_signal.connect(self.preview_thread.quit)
        self.preview_thread.finished.connect(self.preview_worker.deleteLater)
        self.preview_thread.finished.connect(self.preview_thread.deleteLater)
        self.preview_thread.start()

    def _clear_preview_pills(self):
        while self.preview_pills_layout.count() > 1:
            item = self.preview_pills_layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._preview_pill_widgets = []

    def _sync_preview_pill_checks(self):
        is_video = self.default_format.startswith('MP4')
        cur_qual = self.quality_combo.currentText()
        for btn, pill in self._preview_pill_widgets:
            checked = (pill['mode'] == 'audio' and not is_video) or (
                pill['mode'] == 'video' and is_video and pill['quality'] == cur_qual)
            btn.setChecked(checked)

    def _apply_preview_format_pill(self, pill):
        if pill['mode'] == 'audio':
            self._on_settings_format_changed(self.FORMAT_OPTIONS[1])
        else:
            self._on_settings_format_changed(self.FORMAT_OPTIONS[0])
            idx = self.quality_combo.findText(pill['quality'])
            if idx != -1:
                self.quality_combo.setCurrentIndex(idx)
        self._sync_preview_pill_checks()

    def _dismiss_preview(self):
        self.current_preview = None
        self._clear_preview_pills()
        self.preview_pills_wrap.setVisible(False)
        self.preview_playlist_badge.setVisible(False)
        self.preview_card.setVisible(False)

    def _on_preview_ready(self, info):
        self.parse_btn.setEnabled(True)
        self.parse_btn.setText('Parse')
        self.current_preview = info
        if 'thumbnail_data' in info:
            pixmap = QPixmap()
            pixmap.loadFromData(info['thumbnail_data'])
        else:
            pixmap = make_placeholder_pixmap(150, 90)
        self.preview_thumb.setPixmap(_round_pixmap(pixmap, 150, 88, 10))
        self.preview_title.setText(info.get('title', 'Unknown title'))

        is_playlist = info.get('_type') == 'playlist' or isinstance(info.get('entries'), list)
        self._clear_preview_pills()
        if is_playlist:
            entries = info.get('entries')
            count = info.get('playlist_count') or (len(entries) if isinstance(entries, list) else 0)
            badge_txt = f'Playlist • {count} video{"s" if count != 1 else ""}' if count else 'Playlist'
            self.preview_playlist_badge.setText(badge_txt)
            self.preview_playlist_badge.setVisible(True)
            self.preview_pills_wrap.setVisible(False)
            extractor = info.get('extractor_key') or 'Playlist'
            uploader = info.get('uploader') or info.get('channel') or ''
            meta_parts = [p for p in [extractor, uploader] if p]
            self.preview_meta.setText('  \u2022  '.join(meta_parts))
        else:
            self.preview_playlist_badge.setVisible(False)
            duration = int(info.get('duration') or 0)
            minutes, seconds = divmod(duration, 60)
            extractor = info.get('extractor_key') or 'Source'
            height = info.get('height')
            quality_txt = f'{height}p' if height else ''
            dur_txt = f'{minutes}:{seconds:02d}' if duration > 0 else ''
            meta_parts = [p for p in [extractor, dur_txt, quality_txt] if p]
            self.preview_meta.setText('  \u2022  '.join(meta_parts))
            pills = _extract_preview_format_pills(info)
            if pills:
                for i, pill in enumerate(pills):
                    btn = QPushButton(pill['label'])
                    btn.setObjectName('formatPill')
                    btn.setCheckable(True)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn.clicked.connect(lambda _=False, p=pill: self._apply_preview_format_pill(p))
                    self.preview_pills_layout.insertWidget(i, btn)
                    self._preview_pill_widgets.append((btn, pill))
                self._sync_preview_pill_checks()
                self.preview_pills_wrap.setVisible(True)
            else:
                self.preview_pills_wrap.setVisible(False)

        self.preview_desc.setText((info.get('description') or '')[:180])
        self.preview_card.setVisible(True)

    def _on_preview_error(self, error):
        self.parse_btn.setEnabled(True)
        self.parse_btn.setText('Parse')
        QMessageBox.critical(self, 'Preview Error', f'Failed to fetch preview:\n{error}')

    def start_download_from_home(self):
        fmt = self.default_format
        quality = self.quality_combo.currentText()
        audio = self.audio_combo.currentText()
        subtitle = f"{fmt.split(' ')[0]} \u2022 {quality if fmt.startswith('MP4') else audio}"

        if self.batch_toggle_btn.isChecked():
            urls = [u.strip() for u in self.batch_input.toPlainText().splitlines() if u.strip()]
            if not urls:
                QMessageBox.warning(self, 'Input Needed', 'Please paste at least one video URL!')
                return
            for url in urls:
                options = build_download_options(
                    self.download_path, fmt, quality, audio,
                    self.multi_threading, self.auto_convert,
                    embed_thumbnails=self.embed_thumbnails)
                self._queue_task(url, options, url, subtitle)
            self.batch_input.clear()
            return

        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, 'Input Needed', 'Please paste a video URL first!')
            return
        options = build_download_options(
            self.download_path, fmt, quality, audio,
            self.multi_threading, self.auto_convert,
            embed_thumbnails=self.embed_thumbnails)

        title = url
        thumb_pixmap = None
        if self.current_preview and self.current_preview.get('webpage_url') == url:
            title = self.current_preview.get('title', url)
            if 'thumbnail_data' in self.current_preview:
                thumb_pixmap = QPixmap()
                thumb_pixmap.loadFromData(self.current_preview['thumbnail_data'])

        self._queue_task(url, options, title, subtitle, thumb_pixmap)
        self.url_input.clear()
        self.preview_card.setVisible(False)
        self.current_preview = None

    def _queue_task(self, url, options, title, subtitle, thumb_pixmap=None):
        task = DownloadTask(url, options, title, subtitle, thumb_pixmap,
                             self.ffmpeg_path, self.download_path)
        task.finished.connect(lambda success, msg, t=task: self._on_task_finished(t, success, msg))
        self.active_tasks.append(task)
        if self._running_count() < self.max_concurrent:
            task.start()
        else:
            self.pending_tasks.append(task)
        self.refresh_active_list()
        self._select_home_tab('active')

    def _running_count(self):
        return sum(1 for t in self.active_tasks if t.started)

    def _drain_pending(self):
        if self._cancelling_all:
            return
        while self.pending_tasks and self._running_count() < self.max_concurrent:
            task = self.pending_tasks.pop(0)
            if task.status in TERMINAL_STATUSES:
                continue
            task.start()

    def _on_task_finished(self, task, success, message):
        if task in self.active_tasks:
            self.active_tasks.remove(task)
        if task in self.pending_tasks:
            self.pending_tasks.remove(task)
        self.completed_tasks.insert(0, task)

        if self.keep_history:
            status = 'Completed' if success else ('Cancelled' if message == 'Cancelled' else 'Failed')
            thumb_path = _save_cached_thumb(task.thumb_pixmap)
            entry = {
                'title': task.title,
                'url': task.url,
                'subtitle': task.subtitle,
                'status': status,
                'path': task.save_path,
                'date': time.strftime('%Y-%m-%d %H:%M'),
                'thumb': thumb_path,
            }
            self.history.insert(0, entry)
            self._save_history()
            self.refresh_history_list()

        self.refresh_active_list()
        self.refresh_completed_list()

        if success and self.notify_complete:
            self._notify(task.title, 'Download completed!')
        elif not success and message != 'Cancelled':
            QMessageBox.warning(self, 'Download Failed', f'{task.title}\n\n{message}')

        self._drain_pending()

    def _notify(self, title, message):
        if self.tray_icon:
            self.tray_icon.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 4000)

    def refresh_active_list(self):
        self._rebuild_list(
            self.home_active_layout, self.active_tasks, 'active',
            'No active downloads',
            'Paste a video or playlist link above to start downloading.')
        self.active_tab_btn.setText(f'Active Downloads  ({len(self.active_tasks)})')
        self._update_session_stats()

    def refresh_completed_list(self):
        self._rebuild_list(
            self.home_completed_layout, self.completed_tasks, 'completed',
            'Nothing completed yet',
            'Downloads finished during this session will appear here.')
        self.completed_tab_btn.setText(f'Completed  ({len(self.completed_tasks)})')
        self._update_session_stats()

    def refresh_history_list(self):
        self._rebuild_history_list()
        self._update_session_stats()

    # ------------------------------------------------------------------
    # History page
    # ------------------------------------------------------------------

    def build_history_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        header_row = QHBoxLayout()
        header = QLabel('History')
        header.setObjectName('pageTitle')
        header_row.addWidget(header)
        header_row.addStretch()
        clear_btn = QPushButton(' Clear All')
        clear_btn.setObjectName('dangerBtn')
        set_btn_icon(clear_btn, 'trash', 14, 'danger')
        clear_btn.clicked.connect(self._clear_history)
        header_row.addWidget(clear_btn)
        layout.addLayout(header_row)

        sub = QLabel('Every video you have downloaded with WizVid, kept across sessions.')
        sub.setObjectName('muted')
        layout.addWidget(sub)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(12)
        self.history_search_input = QLineEdit()
        self.history_search_input.setPlaceholderText('Search history by title, format, or URL...')
        self.history_search_input.setClearButtonEnabled(True)
        self.history_search_input.setFixedHeight(38)
        self.history_search_input.textChanged.connect(self._rebuild_history_list)
        toolbar.addWidget(self.history_search_input, 1)

        filt_track = QFrame()
        filt_track.setObjectName('segmentTrack')
        filt_track.setFixedHeight(38)
        ft = QHBoxLayout(filt_track)
        ft.setContentsMargins(3, 3, 3, 3)
        ft.setSpacing(2)
        self.history_filter_btns = {}
        for mode, lbl in (('all', 'All'), ('video', 'Video'), ('audio', 'Audio')):
            btn = QPushButton(lbl)
            btn.setObjectName('segmentBtn')
            btn.setCheckable(True)
            btn.setChecked(mode == self.history_filter)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, m=mode: self._set_history_filter(m))
            ft.addWidget(btn)
            self.history_filter_btns[mode] = btn
        toolbar.addWidget(filt_track)

        self.history_count_lbl = QLabel('')
        self.history_count_lbl.setObjectName('itemMeta')
        self.history_count_lbl.setMinimumWidth(54)
        self.history_count_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        toolbar.addWidget(self.history_count_lbl)
        layout.addLayout(toolbar)

        self.history_container, self.history_layout = self._make_list_container()
        layout.addWidget(self.history_container, 1)
        return page

    def _set_history_filter(self, mode):
        self.history_filter = mode
        if hasattr(self, 'history_filter_btns'):
            for m, btn in self.history_filter_btns.items():
                btn.setChecked(m == mode)
        self._rebuild_history_list()

    def _filtered_history(self):
        query = ''
        if hasattr(self, 'history_search_input'):
            query = self.history_search_input.text().strip().lower()
        mode = self.history_filter
        matched = []
        for entry in self.history:
            sub = str(entry.get('subtitle', '')).upper()
            if mode == 'video' and 'MP4' not in sub and 'VIDEO' not in sub:
                continue
            if mode == 'audio' and 'MP3' not in sub and 'AUDIO' not in sub:
                continue
            if query:
                haystack = ' '.join(str(entry.get(k, '')) for k in ('title', 'subtitle', 'url', 'date')).lower()
                if query not in haystack:
                    continue
            matched.append(entry)
        return matched

    def _redownload_history_entry(self, url):
        if not url:
            return
        self.switch_page('home')
        if self.batch_toggle_btn.isChecked():
            self.batch_toggle_btn.setChecked(False)
        self.url_input.setText(url)
        self._dismissed_clipboard_url = url
        self.clipboard_chip.setVisible(False)
        if self.parse_btn.isEnabled():
            self.parse_url()

    def _copy_history_url(self, url):
        if not url:
            return
        self._dismissed_clipboard_url = url
        try:
            QApplication.clipboard().setText(url)
        except Exception:
            pass
        if hasattr(self, 'clipboard_chip'):
            self.clipboard_chip.setVisible(False)

    def _remove_history_entry(self, entry):
        if entry in self.history:
            _cleanup_cached_thumb(entry.get('thumb'))
            self.history.remove(entry)
            self._save_history()
            self.refresh_history_list()

    def _rebuild_history_list(self):
        layout = self.history_layout
        while layout.count() > 1:
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        filtered = self._filtered_history()
        total = len(self.history)
        if hasattr(self, 'history_count_lbl'):
            if len(filtered) == total:
                self.history_count_lbl.setText(f'{total} item{"s" if total != 1 else ""}')
            else:
                self.history_count_lbl.setText(f'{len(filtered)} of {total}')
        if not total:
            layout.insertWidget(
                0, self._make_empty_state(
                    'history', 'No download history yet',
                    'Finished downloads will automatically appear here.'))
            return
        if not filtered:
            layout.insertWidget(
                0, self._make_empty_state(
                    'history', 'No matching downloads',
                    'Try a different search term or clear your filter.'))
            return
        for i, entry in enumerate(filtered):
            layout.insertWidget(i, self._make_history_row(entry))

    def _make_history_row(self, entry):
        row = QFrame()
        row.setObjectName('downloadItem')
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 12, 12, 12)
        h.setSpacing(10)
        thumb_lbl = QLabel()
        thumb_lbl.setFixedSize(48, 48)
        thumb_lbl.setScaledContents(True)
        tpath = entry.get('thumb') or ''
        tpm = QPixmap(tpath) if (tpath and os.path.isfile(tpath)) else QPixmap()
        if not tpm.isNull():
            thumb_lbl.setPixmap(_round_pixmap(tpm, 48, 48, 9))
        else:
            thumb_lbl.setPixmap(make_placeholder_pixmap(48, 48))
        h.addWidget(thumb_lbl)

        completed = entry.get('status') == 'Completed'
        info = QVBoxLayout()
        info.setSpacing(3)
        title = QLabel(entry.get('title', 'Untitled'))
        title.setObjectName('itemTitle')
        title.setWordWrap(True)
        info.addWidget(title)
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)
        st_icon = QLabel()
        st_icon.setProperty('wiz_icon', 'circle-check' if completed else 'circle-x')
        st_icon.setProperty('wiz_icon_size', 13)
        st_icon.setProperty('wiz_icon_color', '#22c55e' if completed else '#ef4444')
        apply_widget_icon(st_icon)
        meta_row.addWidget(st_icon)
        meta = QLabel(f"{entry.get('subtitle', '')}  \u2022  {entry.get('date', '')}")
        meta.setObjectName('itemMeta')
        meta_row.addWidget(meta)
        meta_row.addStretch()
        info.addLayout(meta_row)
        h.addLayout(info, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        url = entry.get('url') or ''
        if url:
            redl_btn = QPushButton()
            redl_btn.setObjectName('iconBtn')
            redl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            redl_btn.setToolTip('Re-download (load URL on Home)')
            set_btn_icon(redl_btn, 'rotate-ccw', 14, 'accent1')
            redl_btn.clicked.connect(lambda _=False, u=url: self._redownload_history_entry(u))
            actions.addWidget(redl_btn)

            copy_btn = QPushButton()
            copy_btn.setObjectName('iconBtn')
            copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            copy_btn.setToolTip('Copy link')
            set_btn_icon(copy_btn, 'link', 14, 'muted')
            copy_btn.clicked.connect(lambda _=False, u=url: self._copy_history_url(u))
            actions.addWidget(copy_btn)

        open_btn = QPushButton()
        open_btn.setObjectName('iconBtn')
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setToolTip('Open download folder')
        set_btn_icon(open_btn, 'folder-open', 14, 'text')
        path = entry.get('path') or os.path.expanduser('~')
        open_btn.clicked.connect(lambda checked=False, p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(p)))
        actions.addWidget(open_btn)

        remove_btn = QPushButton()
        remove_btn.setObjectName('iconBtn')
        remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_btn.setToolTip('Remove from history')
        set_btn_icon(remove_btn, 'x', 13, 'muted')
        remove_btn.clicked.connect(lambda _=False, e=entry: self._remove_history_entry(e))
        actions.addWidget(remove_btn)

        h.addLayout(actions)
        return row

    def _clear_history(self):
        if not self.history:
            return
        resp = QMessageBox.question(
            self, 'Clear History', 'Delete all download history? This cannot be undone.')
        if resp == QMessageBox.StandardButton.Yes:
            for entry in self.history:
                _cleanup_cached_thumb(entry.get('thumb'))
            self.history.clear()
            self._save_history()
            self.refresh_history_list()

    # ------------------------------------------------------------------
    # Settings page
    # ------------------------------------------------------------------

    def build_settings_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 24, 28, 24)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setSpacing(18)

        header = QLabel('Settings')
        header.setObjectName('pageTitle')
        layout.addWidget(header)

        # Appearance -----------------------------------------------------
        appearance_card = QFrame()
        appearance_card.setObjectName('card')
        ac = QVBoxLayout(appearance_card)
        ac.setContentsMargins(18, 18, 18, 18)
        ac.setSpacing(12)
        ac_title = icon_text('palette', 'Appearance', 15, 'accent1', 'sectionTitle')
        ac.addWidget(ac_title)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        self.theme_buttons = {}
        for name in THEMES.keys():
            btn = QPushButton(name)
            btn.setObjectName('themeBtn')
            btn.setIcon(_color_dot_icon(THEMES[name]['accent1'], 10))
            btn.setIconSize(QSize(10, 10))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setCheckable(True)
            btn.setChecked(name == self.theme_name)
            btn.clicked.connect(lambda checked, n=name: self.apply_theme(n))
            theme_row.addWidget(btn)
            self.theme_buttons[name] = btn
        ac.addLayout(theme_row)
        layout.addWidget(appearance_card)

        # Download Engine --------------------------------------------------
        dl_card = QFrame()
        dl_card.setObjectName('card')
        dc = QVBoxLayout(dl_card)
        dc.setContentsMargins(18, 18, 18, 18)
        dc.setSpacing(14)
        dc_title = icon_text('zap', 'Download Engine', 15, 'accent1', 'sectionTitle')
        dc.addWidget(dc_title)

        engine_note = QLabel(
            'Format, quality, and save folder are set directly on the Home screen '
            'and remembered automatically.'
        )
        engine_note.setObjectName('muted')
        engine_note.setWordWrap(True)
        dc.addWidget(engine_note)

        concurrency_row = QHBoxLayout()
        concurrency_lbl = QLabel('Max Concurrent Downloads')
        concurrency_lbl.setStyleSheet('font-weight: 600; font-size: 13px;')
        self.concurrency_spin = StepperControl(1, 6, self.max_concurrent)
        self.concurrency_spin.valueChanged.connect(self._on_concurrency_changed)
        concurrency_row.addWidget(concurrency_lbl)
        concurrency_row.addStretch()
        concurrency_row.addWidget(self.concurrency_spin)
        dc.addLayout(concurrency_row)

        self.settings_auto_convert_toggle = ToggleSwitch(checked=self.auto_convert)
        self.settings_auto_convert_toggle.toggled.connect(self._on_auto_convert_toggled)
        dc.addLayout(self._toggle_row(
            'Auto Convert', 'Automatically remux/convert to the chosen format',
            self.settings_auto_convert_toggle))

        self.settings_multi_thread_toggle = ToggleSwitch(checked=self.multi_threading)
        self.settings_multi_thread_toggle.toggled.connect(self._on_multi_thread_toggled)
        dc.addLayout(self._toggle_row(
            'Multi-Threading', 'Use multiple connections for faster downloads',
            self.settings_multi_thread_toggle))

        self.embed_thumb_toggle = ToggleSwitch(checked=self.embed_thumbnails)
        self.embed_thumb_toggle.toggled.connect(self._on_embed_thumb_toggled)
        dc.addLayout(self._toggle_row(
            'Embed Thumbnails', 'Embed cover art into downloaded MP4, MP3, and playlist files',
            self.embed_thumb_toggle))

        layout.addWidget(dl_card)

        # Behavior -----------------------------------------------------
        beh_card = QFrame()
        beh_card.setObjectName('card')
        beh = QVBoxLayout(beh_card)
        beh.setContentsMargins(18, 18, 18, 18)
        beh.setSpacing(14)
        beh_title = icon_text('bell', 'Behavior', 15, 'accent1', 'sectionTitle')
        beh.addWidget(beh_title)

        self.notify_toggle = ToggleSwitch(checked=self.notify_complete)
        self.notify_toggle.toggled.connect(self._on_notify_toggled)
        beh.addLayout(self._toggle_row(
            'Notify on Completion', 'Show a notification when a download finishes',
            self.notify_toggle))

        self.auto_update_toggle = ToggleSwitch(checked=self.auto_update_ytdlp)
        self.auto_update_toggle.toggled.connect(self._on_auto_update_toggled)
        beh.addLayout(self._toggle_row(
            'Auto-check for Updates', 'Keep yt-dlp updated automatically on launch',
            self.auto_update_toggle))

        self.tray_toggle = ToggleSwitch(checked=self.minimize_to_tray)
        self.tray_toggle.toggled.connect(self._on_tray_toggled)
        beh.addLayout(self._toggle_row(
            'Minimize to Tray', 'Keep WizVid running in the system tray when closed',
            self.tray_toggle))

        layout.addWidget(beh_card)

        # History -----------------------------------------------------
        hist_card = QFrame()
        hist_card.setObjectName('card')
        hc = QVBoxLayout(hist_card)
        hc.setContentsMargins(18, 18, 18, 18)
        hc.setSpacing(14)
        hc_title = icon_text('history', 'History', 15, 'accent1', 'sectionTitle')
        hc.addWidget(hc_title)

        self.keep_history_toggle = ToggleSwitch(checked=self.keep_history)
        self.keep_history_toggle.toggled.connect(self._on_keep_history_toggled)
        hc.addLayout(self._toggle_row(
            'Keep Download History', 'Save a record of everything you download',
            self.keep_history_toggle))

        self.retention_combo = ModernComboBox()
        self.retention_combo.setMinimumWidth(145)
        self.retention_combo.addItems(['Never', 'After 7 days', 'After 30 days', 'After 90 days'])
        idx = self.retention_combo.findText(self.history_retention)
        if idx != -1:
            self.retention_combo.setCurrentIndex(idx)
        self.retention_combo.currentTextChanged.connect(self._on_retention_changed)
        hc.addLayout(self._toggle_row(
            'Auto-clear History', 'Automatically remove old entries from download history',
            self.retention_combo))

        clear_hist_btn = QPushButton(' Clear History Now')
        clear_hist_btn.setObjectName('dangerBtn')
        set_btn_icon(clear_hist_btn, 'trash', 14, 'danger')
        clear_hist_btn.clicked.connect(self._clear_history)
        hc.addWidget(clear_hist_btn)

        layout.addWidget(hist_card)

        # About -----------------------------------------------------
        about_card = QFrame()
        about_card.setObjectName('card')
        abt = QVBoxLayout(about_card)
        abt.setContentsMargins(18, 18, 18, 18)
        abt.setSpacing(10)
        abt_title = icon_text('info', 'About', 15, 'accent1', 'sectionTitle')
        abt.addWidget(abt_title)
        version_row = QHBoxLayout()
        version_row.setSpacing(4)
        version_lbl = QLabel(f'WizVid v{APP_VERSION} — Made with')
        version_lbl.setObjectName('muted')
        version_row.addWidget(version_lbl)
        heart_lbl = QLabel()
        heart_lbl.setProperty('wiz_icon', 'heart')
        heart_lbl.setProperty('wiz_icon_size', 13)
        heart_lbl.setProperty('wiz_icon_color', 'accent1')
        apply_widget_icon(heart_lbl)
        version_row.addWidget(heart_lbl)
        version_tail = QLabel('for dreamers')
        version_tail.setObjectName('muted')
        version_row.addWidget(version_tail)
        version_row.addStretch()
        version_wrap = QWidget()
        version_wrap.setLayout(version_row)
        abt.addWidget(version_wrap)
        self.credit_lbl = QLabel(
            f'<a href="https://rizve.netlify.app/" style="color:{CURRENT_THEME["accent1"]};">'
            'Visit creator\'s page</a>')
        self.credit_lbl.setOpenExternalLinks(True)
        abt.addWidget(self.credit_lbl)
        self.ytdlp_status_label = QLabel(f'yt-dlp v{yt_dlp.version.__version__}')
        self.ytdlp_status_label.setObjectName('muted')
        self.ytdlp_status_label.setWordWrap(True)
        abt.addWidget(self.ytdlp_status_label)
        about_btns = QHBoxLayout()
        self.check_update_btn = QPushButton(' Check for yt-dlp Updates')
        set_btn_icon(self.check_update_btn, 'refresh-cw', 14, 'text')
        self.check_update_btn.clicked.connect(
            lambda _=False: self._start_ytdlp_update_check(manual=True))
        reset_btn = QPushButton(' Reset All Settings')
        reset_btn.setObjectName('dangerBtn')
        set_btn_icon(reset_btn, 'rotate-ccw', 14, 'danger')
        reset_btn.clicked.connect(self._reset_settings)
        about_btns.addWidget(self.check_update_btn)
        about_btns.addWidget(reset_btn)
        abt.addLayout(about_btns)
        layout.addWidget(about_card)

        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # Settings & Home change handlers (single source of truth)
    # ------------------------------------------------------------------

    def apply_theme(self, name):
        if name not in THEMES:
            return
        self.theme_name = name
        self.settings.setValue('theme_name', name)
        global CURRENT_THEME
        CURRENT_THEME = THEMES[name]
        _icon_cache.clear()
        self.setStyleSheet(build_stylesheet(THEMES[name]))
        if hasattr(self, 'theme_buttons'):
            for n, btn in self.theme_buttons.items():
                btn.setChecked(n == name)
        if hasattr(self, 'logo_title_lbl'):
            self.logo_title_lbl.setText(
                f'Wiz<span style="color:{CURRENT_THEME["accent1"]};">Vid</span>')
        if hasattr(self, 'credit_lbl'):
            self.credit_lbl.setText(
                f'<a href="https://rizve.netlify.app/" style="color:{CURRENT_THEME["accent1"]};">'
                'Visit creator\'s page</a>')
        if hasattr(self, 'home_banner'):
            bpath, realm = _resolve_banner_path(name)
            self.home_banner.set_banner(bpath, realm, animate=self.isVisible())
        self._refresh_icons()

    def _refresh_icons(self):
        """Re-tint every icon and custom-painted widget after a theme change."""
        for w in self.findChildren(QWidget):
            if w.property('wiz_icon'):
                apply_widget_icon(w)
            elif w.property('wiz_logo'):
                w.setPixmap(logo_pixmap(int(w.property('wiz_logo'))))
            elif isinstance(w, (ToggleSwitch, ModernComboBox, ArcaneProgressBar)):
                w.update()
        if hasattr(self, 'home_active_layout'):
            self.refresh_active_list()
            self.refresh_completed_list()
        if hasattr(self, 'history_layout'):
            self.refresh_history_list()
        if hasattr(self, 'drop_overlay') and self.drop_overlay.isVisible():
            self.drop_overlay.update()
        if self.tray_icon is not None:
            self.tray_icon.setIcon(app_icon())

    def select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, 'Select Download Folder', self.download_path)
        if folder:
            self.download_path = folder
            self.settings.setValue('download_path', folder)
            if hasattr(self, 'path_btn'):
                self.path_btn.setFullPath(folder)

    def _on_settings_format_changed(self, text):
        self.default_format = text
        self.settings.setValue('default_format', text)
        is_video = text.startswith('MP4')
        if hasattr(self, 'video_mode_btn') and self.video_mode_btn.isChecked() != is_video:
            self.video_mode_btn.setChecked(is_video)
        if hasattr(self, 'audio_mode_btn') and self.audio_mode_btn.isChecked() == is_video:
            self.audio_mode_btn.setChecked(not is_video)
        if hasattr(self, 'home_quality_label'):
            self.home_quality_label.setText('Quality' if is_video else 'Audio Bitrate')
        if hasattr(self, 'quality_combo'):
            self.quality_combo.setVisible(is_video)
        if hasattr(self, 'audio_combo'):
            self.audio_combo.setVisible(not is_video)
        if getattr(self, '_preview_pill_widgets', None):
            self._sync_preview_pill_checks()

    def _on_settings_quality_changed(self, text):
        self.default_quality = text
        self.settings.setValue('default_quality', text)
        if getattr(self, '_preview_pill_widgets', None):
            self._sync_preview_pill_checks()

    def _on_settings_audio_changed(self, text):
        self.default_audio = text
        self.settings.setValue('default_audio', text)

    def _on_auto_convert_toggled(self, checked):
        self.auto_convert = checked
        self.settings.setValue('auto_convert', checked)

    def _on_multi_thread_toggled(self, checked):
        self.multi_threading = checked
        self.settings.setValue('multi_threading', checked)

    def _on_embed_thumb_toggled(self, checked):
        self.embed_thumbnails = checked
        self.settings.setValue('embed_thumbnails', checked)

    def _on_concurrency_changed(self, value):
        self.max_concurrent = value
        self.settings.setValue('max_concurrent', value)
        self._update_session_stats()
        self._drain_pending()

    def _on_notify_toggled(self, checked):
        self.notify_complete = checked
        self.settings.setValue('notify_complete', checked)

    def _on_auto_update_toggled(self, checked):
        self.auto_update_ytdlp = checked
        self.settings.setValue('auto_update_ytdlp', checked)

    def _on_tray_toggled(self, checked):
        self.minimize_to_tray = checked
        self.settings.setValue('minimize_to_tray', checked)
        if checked and not self.tray_icon:
            self._setup_tray_icon()
        elif not checked and self.tray_icon:
            self.tray_icon.hide()
            self.tray_icon = None

    def _on_keep_history_toggled(self, checked):
        self.keep_history = checked
        self.settings.setValue('keep_history', checked)

    def _on_retention_changed(self, text):
        self.history_retention = text
        self.settings.setValue('history_retention', text)
        self._prune_history_by_retention()
        self.refresh_history_list()

    def _reset_settings(self):
        resp = QMessageBox.question(
            self, 'Reset Settings',
            'Reset all settings to their defaults? Your download history will be kept.')
        if resp == QMessageBox.StandardButton.Yes:
            history_json = self.settings.value('history_json', '[]')
            self.settings.clear()
            self.settings.setValue('history_json', history_json)
            QMessageBox.information(
                self, 'Settings Reset',
                'Settings have been reset. Please restart WizVid for all changes to apply.')

    # ------------------------------------------------------------------
    # System tray
    # ------------------------------------------------------------------

    def _setup_tray_icon(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_icon = QSystemTrayIcon(app_icon(), self)
        menu = QMenu()
        show_action = menu.addAction('Show WizVid')
        show_action.triggered.connect(self.showNormal)
        quit_action = menu.addAction('Quit')
        quit_action.triggered.connect(self.quit_app)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(
            lambda reason: self.showNormal()
            if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray_icon.show()

    def closeEvent(self, event):
        if self.minimize_to_tray and self.tray_icon:
            event.ignore()
            self.hide()
            self.tray_icon.showMessage(
                'WizVid', 'Still running in the tray.',
                QSystemTrayIcon.MessageIcon.Information, 2000)
        else:
            if self.active_tasks:
                self._cancel_all_downloads(wait=True)
            event.accept()

    def quit_app(self):
        if self.active_tasks:
            self._cancel_all_downloads(wait=True)
        QApplication.quit()


if __name__ == '__main__':
    app = QApplication(sys.argv)
    app.setApplicationName('WizVid')
    app.setDesktopFileName('wizvid')
    app.setWindowIcon(app_icon())
    window = VideoDownloader()
    window.show()
    sys.exit(app.exec())