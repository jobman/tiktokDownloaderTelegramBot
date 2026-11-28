import os
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import instaloader
import yt_dlp
from yt_dlp.utils import DownloadError

from settings import YT_DLP_FRAGMENT_RETRIES, YT_DLP_RETRIES, YT_DLP_SOCKET_TIMEOUT
from silent_logging import YT_DLP_LOGGER


class InstagramDownloadError(RuntimeError):
    """A short download error suitable for the Telegram chat."""


def get_shortcode_from_url(url):
    match = re.search(r'(?:/p/|/reel/)([A-Za-z0-9_-]+)', url)
    if not match:
        raise ValueError('Невалидная ссылка на Instagram')
    return match.group(1)


def _download_with_yt_dlp(url, cookies_file=None):
    with TemporaryDirectory(prefix='instagram-') as directory:
        finished_files = []
        options = {
            'format': 'best/bestvideo+bestaudio/bestvideo',
            'merge_output_format': 'mp4',
            'outtmpl': str(Path(directory) / '%(id)s.%(ext)s'),
            'playlistend': 1,
            'post_hooks': [finished_files.append],
            'quiet': True,
            'no_warnings': True,
            'noprogress': True,
            'logger': YT_DLP_LOGGER,
            'retries': YT_DLP_RETRIES,
            'fragment_retries': YT_DLP_FRAGMENT_RETRIES,
            'skip_unavailable_fragments': False,
            'socket_timeout': YT_DLP_SOCKET_TIMEOUT,
        }
        if cookies_file:
            # yt-dlp saves updated cookies on close. Let it update only the copy.
            cookie_copy = Path(directory) / 'cookies.txt'
            try:
                shutil.copyfile(cookies_file, cookie_copy)
            except OSError as error:
                raise InstagramDownloadError('Не удалось открыть файл сессии Instagram.') from error
            options['cookiefile'] = str(cookie_copy)

        with yt_dlp.YoutubeDL(options) as downloader:
            downloader.extract_info(url, download=True)

        if finished_files:
            video = Path(finished_files[0]).read_bytes()
            if video:
                return video
        raise InstagramDownloadError('В публикации Instagram не найдено видео для скачивания.')


def _is_access_error(message):
    return any(marker in message for marker in (
        "isn't available to everyone",
        "can't be seen by certain audiences",
        'restricted video',
        'login is required',
        'registered users',
        'redirected to the login page',
        'empty media response',
    ))


def get_instagram_video_by_yt_dlp(url):
    shortcode = get_shortcode_from_url(url)
    # Strip tracking parameters and punctuation copied from chat.
    url = f'https://www.instagram.com/p/{shortcode}/'
    try:
        return _download_with_yt_dlp(url)
    except DownloadError as anonymous_error:
        cookies_file = os.getenv('INSTAGRAM_COOKIES_FILE')
        if not cookies_file or not _is_access_error(str(anonymous_error).lower()):
            raise
        return _download_with_yt_dlp(url, cookies_file)


def _download_with_instaloader(shortcode, username, password):
    with instaloader.Instaloader(quiet=True, request_timeout=YT_DLP_SOCKET_TIMEOUT) as loader:
        loader.context.error = lambda *args, **kwargs: None
        if username and password:
            loader.login(username, password)

        post = instaloader.Post.from_shortcode(loader.context, shortcode)
        video_url = post.video_url if post.is_video else None
        if post.typename == 'GraphSidecar':
            video_url = next((node.video_url for node in post.get_sidecar_nodes()
                              if node.is_video and node.video_url), None)
        if not video_url:
            raise InstagramDownloadError('Публикация Instagram не содержит видео.')

        with loader.context.get_raw(video_url) as response:
            video = response.content
        if not video:
            raise InstagramDownloadError('Instagram вернул пустой видеофайл.')
        return video


def get_instagram_video(url, username=None, password=None):
    """Download the first video in an Instagram post or Reel."""
    shortcode = get_shortcode_from_url(url)
    try:
        return _download_with_instaloader(shortcode, username, password)
    except (instaloader.exceptions.InstaloaderException, OSError, InstagramDownloadError):
        pass

    try:
        return get_instagram_video_by_yt_dlp(url)
    except DownloadError as error:
        message = str(error).lower()
        if _is_access_error(message):
            text = ('Instagram ограничивает доступ к публикации. Откройте ссылку '
                    'в аккаунте Instagram, у которого есть к ней доступ.')
        elif 'there is no video' in message or 'no video formats' in message:
            text = 'Публикация Instagram не содержит видео.'
        elif 'http error 404' in message:
            text = 'Публикация Instagram недоступна по этой ссылке.'
        elif 'too many requests' in message or 'http error 429' in message:
            text = 'Instagram ограничил частоту запросов. Попробуйте позже.'
        elif 'timed out' in message or 'timeout' in message:
            text = 'Instagram не ответил вовремя (timeout).'
        else:
            text = 'Instagram не отдал видео для скачивания. Попробуйте позже.'
        raise InstagramDownloadError(text) from error
