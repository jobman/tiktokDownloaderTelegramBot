import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from yt_dlp.utils import DownloadError

import instagram_service as instagram


URL = 'https://www.instagram.com/p/DgK8aYOCs3A/'
ACCESS_ERROR = "This content isn't available to everyone: It can't be seen by certain audiences."


class InstagramServiceTests(unittest.TestCase):
    @patch('instagram_service._download_with_instaloader', side_effect=OSError)
    @patch('instagram_service._download_with_yt_dlp', side_effect=DownloadError(ACCESS_ERROR))
    @patch.dict(os.environ, {'INSTAGRAM_COOKIES_FILE': ''})
    def test_reports_audience_restriction(self, downloader, instaloader):
        with self.assertRaisesRegex(instagram.InstagramDownloadError, 'ограничивает доступ'):
            instagram.get_instagram_video(URL)
        downloader.assert_called_once_with(URL)

    @patch('instagram_service._download_with_yt_dlp')
    @patch.dict(os.environ, {'INSTAGRAM_COOKIES_FILE': '/private/instagram-cookies.txt'})
    def test_retries_with_configured_session_on_access_error(self, downloader):
        downloader.side_effect = [DownloadError(ACCESS_ERROR), b'video']
        self.assertEqual(instagram.get_instagram_video_by_yt_dlp(URL + '?igsh=tracking'), b'video')
        self.assertEqual(
            [call.args for call in downloader.call_args_list],
            [(URL,), (URL, '/private/instagram-cookies.txt')],
        )

    @patch('instagram_service._download_with_yt_dlp', side_effect=DownloadError('HTTP Error 429'))
    @patch.dict(os.environ, {'INSTAGRAM_COOKIES_FILE': '/private/instagram-cookies.txt'})
    def test_does_not_use_session_for_rate_limit(self, downloader):
        with self.assertRaises(DownloadError):
            instagram.get_instagram_video_by_yt_dlp(URL)
        downloader.assert_called_once_with(URL)

    @patch('instagram_service.yt_dlp.YoutubeDL')
    def test_failed_download_is_not_returned_as_video(self, youtube_dl):
        def create_partial_then_fail(*args, **kwargs):
            directory = Path(youtube_dl.call_args.args[0]['outtmpl']).parent
            (directory / 'video.mp4.part').write_bytes(b'incomplete')
            raise DownloadError('network error')

        youtube_dl.return_value.__enter__.return_value.extract_info.side_effect = create_partial_then_fail
        with self.assertRaises(DownloadError):
            instagram._download_with_yt_dlp(URL)
        self.assertFalse(Path(youtube_dl.call_args.args[0]['outtmpl']).parent.exists())

    @patch('instagram_service.yt_dlp.YoutubeDL')
    def test_returns_completed_video_and_keeps_session_file_intact(self, youtube_dl):
        def complete_download(*args, **kwargs):
            options = youtube_dl.call_args.args[0]
            cookie_copy = Path(options['cookiefile'])
            self.assertEqual(cookie_copy.read_bytes(), b'session')
            cookie_copy.write_bytes(b'updated')
            video = cookie_copy.with_name('video.mp4')
            video.write_bytes(b'video')
            options['post_hooks'][0](str(video))

        youtube_dl.return_value.__enter__.return_value.extract_info.side_effect = complete_download
        with TemporaryDirectory() as directory:
            cookies_file = Path(directory) / 'source.txt'
            cookies_file.write_bytes(b'session')
            self.assertEqual(instagram._download_with_yt_dlp(URL, cookies_file), b'video')
            self.assertEqual(cookies_file.read_bytes(), b'session')
