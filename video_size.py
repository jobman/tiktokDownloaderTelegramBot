import os
import subprocess
import tempfile

from settings import TELEGRAM_VIDEO_MAX_BYTES, VIDEO_COMPRESSION_TIMEOUT


def _target_bitrates(duration, max_bytes):
    if duration <= 0:
        raise ValueError('Unable to determine video duration')

    # Keep enough room for the MP4 container and Telegram multipart overhead.
    total_bitrate = int(max_bytes * 8 * 0.90 / duration)
    audio_bitrate = min(96_000, max(48_000, total_bitrate // 8))
    video_bitrate = total_bitrate - audio_bitrate
    if video_bitrate < 100_000:
        raise ValueError('Video is too long to fit within the Telegram size limit')
    return video_bitrate, audio_bitrate


def _probe_video_duration(filename):
    result = subprocess.run(
        [
            'ffprobe',
            '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            filename,
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=VIDEO_COMPRESSION_TIMEOUT,
    )
    return float(result.stdout.strip())


def _run_ffmpeg_compression(input_file, output_file, passlog, video_bitrate, audio_bitrate):
    video_options = [
        '-map', '0:v:0',
        '-vf', 'scale=-2:min(720\\,ih)',
        '-c:v', 'libx264',
        '-preset', 'veryfast',
        '-pix_fmt', 'yuv420p',
        '-b:v', str(video_bitrate),
        '-maxrate', str(video_bitrate),
        '-bufsize', str(video_bitrate * 2),
        '-passlogfile', passlog,
    ]
    common = [
        'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-i', input_file,
    ]

    subprocess.run(
        common + video_options + [
            '-pass', '1', '-an', '-f', 'null', os.devnull,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=VIDEO_COMPRESSION_TIMEOUT,
    )
    subprocess.run(
        common + video_options + [
            '-pass', '2',
            '-map', '0:a:0?',
            '-c:a', 'aac',
            '-b:a', str(audio_bitrate),
            '-map_metadata', '-1',
            '-movflags', '+faststart',
            output_file,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=VIDEO_COMPRESSION_TIMEOUT,
    )


def compress_video_bytes(video_bytes, max_bytes=TELEGRAM_VIDEO_MAX_BYTES):
    with tempfile.TemporaryDirectory(prefix='video-compress-') as temp_dir:
        input_file = os.path.join(temp_dir, 'input.mp4')
        output_file = os.path.join(temp_dir, 'output.mp4')
        passlog = os.path.join(temp_dir, 'ffmpeg-pass')

        with open(input_file, 'wb') as file:
            file.write(video_bytes)

        duration = _probe_video_duration(input_file)
        video_bitrate, audio_bitrate = _target_bitrates(duration, max_bytes)
        _run_ffmpeg_compression(
            input_file,
            output_file,
            passlog,
            video_bitrate,
            audio_bitrate,
        )

        with open(output_file, 'rb') as file:
            compressed = file.read()

        if len(compressed) > max_bytes:
            adjusted_video_bitrate = int(
                video_bitrate * max_bytes / len(compressed) * 0.90
            )
            if adjusted_video_bitrate < 100_000:
                raise ValueError('Unable to reduce video below the Telegram size limit')
            _run_ffmpeg_compression(
                input_file,
                output_file,
                f'{passlog}-retry',
                adjusted_video_bitrate,
                audio_bitrate,
            )
            with open(output_file, 'rb') as file:
                compressed = file.read()

        if not compressed or len(compressed) > max_bytes:
            raise ValueError('Unable to reduce video below the Telegram size limit')
        return compressed


def fit_telegram_video(video_bytes, max_bytes=TELEGRAM_VIDEO_MAX_BYTES):
    if len(video_bytes) <= max_bytes:
        return video_bytes
    return compress_video_bytes(video_bytes, max_bytes)
