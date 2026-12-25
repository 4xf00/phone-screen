"""Gemini Live API voice assistant daemon for phoen-screen on vince.

Architecture (Option A: physical volume key trigger, 0% idle CPU):
  * Watches hardware Volume Up (KEY_VOLUMEUP=115) and Volume Down
    (KEY_VOLUMEDOWN=114) evdev nodes via asyncio loop.add_reader (0% idle CPU).
  * Pressing either volume key starts a live bidirectional Gemini Live
    WebSocket session; pressing again ends it immediately (also auto-ends
    after GEMINI_IDLE_TIMEOUT seconds of silence).
  * Suspends mpv audio output (pause + aid=no) while active so bluealsa
    A2DP speaker transport is cleanly handed to aplay, and seamlessly
    resumes music (or starts a newly requested song) when the session ends.
  * Streams 16 kHz mono PCM from hw:0,1 (arecord) to Gemini Live API and
    plays 24 kHz mono PCM responses through bluealsa Bluetooth speaker
    (with automatic fallback to plughw:0,0 earpiece if BT is offline).
  * Publishes live state & transcripts to /run/phoen-voice.json so
    phoen-screen renders a floating Voice HUD overlay in real time.
  * Supports Gemini Live Function Calling tools:
      - music_control (pause/resume/next/prev/volume/status)
      - music_play    (search NetEase Cloud Music via ncm-cli & play)
      - switch_screen (clock/calendar/weather/agents/music)
      - get_device_info (weather/agents/music/time/battery)
      - set_timer     (countdown timer with speaker bell chime)
      - end_conversation
"""

import asyncio
import base64
from collections import deque
import datetime
import glob
import json
import math
import os
import signal
import struct
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from renderer import agents as AAPI
from renderer import layout as L
from renderer import memory as MEM
from renderer import music as MAPI
from renderer import weather as WAPI

ENV_FILE = os.environ.get('PHOEN_GEMINI_ENV', '/etc/phoen-screen/gemini.env')
VOICE_STATE_PATH = '/run/phoen-voice.json'
SCREEN_CMD_PATH = '/run/phoen-screen-cmd.json'
WAKE_KEYWORDS_PATH = '/run/phoen-wake-keywords.txt'
ALARMS_PATH = '/etc/phoen-screen/alarms.json'
DOUBAO_BIN = os.environ.get('PHOEN_DOUBAO_BIN', '/usr/local/bin/doubao')
DOUBAO_WORKDIR = os.environ.get('PHOEN_DOUBAO_WORKDIR', '/var/lib/phoen-voice-agent')
DOUBAO_STATE_PATH = os.path.join(DOUBAO_WORKDIR, 'session.json')
LAYOUT_PATH = os.environ.get('PHOEN_LAYOUT', '/etc/phoen-screen/layout.json')
DEFAULT_KWS_MODEL_DIR = (
    '/opt/phoen-voice-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01'
)
DEFAULT_WAKE_WORDS = '小豆小豆'

KEY_VOLUMEDOWN = 114
KEY_VOLUMEUP = 115
KEY_DEBOUNCE = 0.45

IN_RATE = 16000
OUT_RATE = 24000
CHUNK_BYTES = 2048  # 64 ms at 16 kHz S16_LE mono

WS_ENDPOINT = (
    'wss://generativelanguage.googleapis.com/ws/'
    'google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
)
MODELS_URL = 'https://generativelanguage.googleapis.com/v1beta/models'
DEFAULT_FALLBACK_MODEL = 'gemini-2.5-flash-native-audio-preview-12-2025'


def log(msg):
    print('[voice] %s' % msg, flush=True)


def load_env_file(path=ENV_FILE):
    """Load simple KEY=VALUE lines from env file into os.environ (if unset)."""
    if not os.path.exists(path):
        return
    try:
        with open(path) as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    os.environ[k] = v
    except Exception as e:
        log('failed reading %s: %s' % (path, e))


def _atomic_write_json(path, obj):
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w') as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        log('write %s failed: %s' % (path, e))


def write_voice_state(active, state='idle', user_text='', assistant_text='',
                      tool='', error=''):
    _atomic_write_json(VOICE_STATE_PATH, {
        'active': bool(active),
        'state': state,
        'user_text': user_text[-140:] if user_text else '',
        'assistant_text': assistant_text[-180:] if assistant_text else '',
        'tool': tool or '',
        'error': error or '',
        'ts': time.time(),
    })


def send_screen_cmd(action, **kwargs):
    payload = {'action': action, 'ts': time.time()}
    payload.update(kwargs)
    _atomic_write_json(SCREEN_CMD_PATH, payload)


# ---------------------------------------------------------------------------
# Hardware volume key discovery
# ---------------------------------------------------------------------------

def _has_cap_bit(path, bit):
    try:
        words = [int(w, 16) for w in open(path).read().strip().split()]
    except Exception:
        return False
    word_idx = bit // 64
    bit_off = bit % 64
    if word_idx >= len(words):
        return False
    return bool(words[len(words) - 1 - word_idx] & (1 << bit_off))


def find_volume_key_devs():
    """Return list of (dev_path, name) for hardware volume up/down buttons."""
    found = []
    for p in sorted(glob.glob('/sys/class/input/event*')):
        key_cap = os.path.join(p, 'device/capabilities/key')
        try:
            name = open(os.path.join(p, 'device/name')).read().strip()
        except Exception:
            name = os.path.basename(p)
        # Skip Bluetooth AVRCP remote control; only bind physical phone keys
        if 'avrcp' in name.lower():
            continue
        if _has_cap_bit(key_cap, KEY_VOLUMEUP) or _has_cap_bit(key_cap, KEY_VOLUMEDOWN):
            found.append(('/dev/input/' + os.path.basename(p), name))
    return found


# ---------------------------------------------------------------------------
# Pure-Python PCM chimes & ALSA AudioPlayer
# ---------------------------------------------------------------------------

def synth_chime(notes, rate=OUT_RATE, amp=0.22):
    """Synthesize a soft sine-wave chime as S16_LE mono PCM bytes.

    ``notes`` is a list of ``(freq_hz, duration_sec)`` tuples.
    """
    out = bytearray()
    for freq, dur in notes:
        n = max(1, int(rate * dur))
        fade = max(1, min(n // 4, int(rate * 0.015)))
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / float(fade)
            elif i > n - fade:
                env = (n - i) / float(fade)
            if freq <= 0:
                val = 0
            else:
                # Subtle harmonic warmth
                t = i / float(rate)
                s = (math.sin(2.0 * math.pi * freq * t) * 0.82
                     + math.sin(2.0 * math.pi * freq * 2.0 * t) * 0.18)
                val = int(max(-32767, min(32767, s * env * amp * 32767)))
            out += struct.pack('<h', val)
    return bytes(out)


CHIME_START = synth_chime([(523.25, 0.075), (783.99, 0.11)])
CHIME_END = synth_chime([(783.99, 0.065), (523.25, 0.10)])
CHIME_ERROR = synth_chime([(330.0, 0.09), (0, 0.04), (261.63, 0.14)])
CHIME_TIMER = synth_chime([
    (523.25, 0.12), (659.25, 0.12), (783.99, 0.12), (1046.50, 0.28),
    (0, 0.12),
    (523.25, 0.12), (659.25, 0.12), (783.99, 0.12), (1046.50, 0.34),
], amp=0.30)
CHIME_ALARM = synth_chime([
    (587.33, 0.11), (783.99, 0.11), (987.77, 0.11), (1174.66, 0.26), (0, 0.14),
    (587.33, 0.11), (783.99, 0.11), (987.77, 0.11), (1174.66, 0.26), (0, 0.14),
    (587.33, 0.11), (783.99, 0.11), (987.77, 0.11), (1174.66, 0.40),
], amp=0.34)


def pcm_rms(data):
    """Return normalized 0..1 RMS amplitude of S16_LE PCM bytes."""
    n = len(data) // 2
    if n <= 0:
        return 0.0
    # Sample every 4th sample for ultra-low CPU
    step = 4
    acc = 0.0
    cnt = 0
    for i in range(0, n * 2, 2 * step):
        v = struct.unpack_from('<h', data, i)[0]
        acc += v * v
        cnt += 1
    if cnt <= 0:
        return 0.0
    return math.sqrt(acc / cnt) / 32768.0


class AudioPlayer:
    """Async streaming 24 kHz PCM player via aplay (bluealsa -> earpiece fallback)."""

    def __init__(self, device=None):
        self.device = device or os.environ.get('GEMINI_AUDIO_OUT', 'default')
        self.proc = None
        self.playback_end_ts = 0.0
        self._lock = asyncio.Lock()

    async def _spawn(self, dev):
        args = ['aplay', '-f', 'S16_LE', '-r', str(OUT_RATE), '-c', '1',
                '-t', 'raw', '-q']
        if dev and dev != 'default':
            args.extend(['-D', dev])
        return await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )

    async def ensure_open(self):
        if self.proc is not None and self.proc.returncode is None:
            return True
        self.proc = await self._spawn(self.device)
        # Brief check in case bluealsa transport is offline
        await asyncio.sleep(0.06)
        if self.proc.returncode is not None:
            err = ''
            try:
                err = (await self.proc.stderr.read()).decode('utf-8', 'replace').strip()
            except Exception:
                pass
            log('aplay(%s) failed (%s), falling back to plughw:0,0' % (self.device, err))
            self.proc = await self._spawn('plughw:0,0')
            await asyncio.sleep(0.05)
        return self.proc is not None and self.proc.returncode is None

    async def write(self, pcm_bytes):
        if not pcm_bytes:
            return
        async with self._lock:
            ok = await self.ensure_open()
            if not ok or self.proc.stdin is None:
                return
            try:
                self.proc.stdin.write(pcm_bytes)
                await self.proc.stdin.drain()
                now = time.time()
                dur = len(pcm_bytes) / float(OUT_RATE * 2)
                self.playback_end_ts = max(now, self.playback_end_ts) + dur
            except Exception as e:
                log('aplay write error: %s' % e)
                await self._close_unlocked()

    async def flush(self):
        """Immediately stop queued playback (on barge-in / interruption)."""
        async with self._lock:
            await self._close_unlocked()

    async def drain_and_close(self, max_wait=8.0):
        """Wait for buffered audio to finish playing, then close ALSA device."""
        rem = self.playback_end_ts - time.time()
        if rem > 0:
            await asyncio.sleep(min(max_wait, rem + 0.25))
        async with self._lock:
            if self.proc is not None and self.proc.returncode is None:
                try:
                    if self.proc.stdin:
                        self.proc.stdin.close()
                    await asyncio.wait_for(self.proc.wait(), timeout=2.0)
                except Exception:
                    await self._close_unlocked()
            self.proc = None
            self.playback_end_ts = 0.0

    async def _close_unlocked(self):
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            if self.proc.returncode is None:
                try:
                    self.proc.terminate()
                    await asyncio.wait_for(self.proc.wait(), timeout=0.6)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
        self.playback_end_ts = 0.0

    def is_playing(self, tail_sec=0.45):
        return time.time() < (self.playback_end_ts + tail_sec)


async def play_one_shot_pcm(pcm_bytes):
    player = AudioPlayer()
    await player.write(pcm_bytes)
    await player.drain_and_close(max_wait=3.0)


# ---------------------------------------------------------------------------
# Music suspension (cleanly release bluealsa during voice session)
# ---------------------------------------------------------------------------

def suspend_music_for_voice():
    """Pause mpv and detach its audio output so bluealsa is free for aplay.

    Returns dict with previous state so we can restore it after voice ends.
    """
    info = {'was_playing': False, 'volume': None, 'user_changed_music': False}
    if not MAPI.is_available():
        return info
    res = MAPI._mpv_pipeline([
        ['get_property', 'pause'],
        ['get_property', 'idle-active'],
        ['get_property', 'volume'],
    ], timeout=0.22)

    def _v(i):
        r = res[i] if i < len(res) else None
        return r.get('data') if isinstance(r, dict) and r.get('error') == 'success' else None

    m_pause = _v(0)
    m_idle = _v(1)
    m_vol = _v(2)
    info['volume'] = m_vol

    if m_idle is False and m_pause is False:
        info['was_playing'] = True
        MAPI._mpv_pipeline([
            ['set_property', 'pause', True],
            ['set_property', 'aid', 'no'],
        ], timeout=0.22)
        log('suspended mpv playback to free bluealsa')
    elif m_idle is False:
        # Even if paused, ensure SDL/ALSA audio device is released
        MAPI._mpv_cmd('set_property', 'aid', 'no', timeout=0.20)
    return info


def _run_play_song_list(songs):
    """Play first song immediately and append remaining tracks to ncm-cli queue."""
    if not songs:
        return
    first = songs[0]
    try:
        subprocess.run(
            [MAPI.NCM_BIN, 'play', '--song',
             '--encrypted-id', str(first['encryptedId']),
             '--original-id', str(first['originalId'])],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        for s in songs[1:8]:
            subprocess.run(
                [MAPI.NCM_BIN, 'queue', 'add',
                 '--encrypted-id', str(s['encryptedId']),
                 '--original-id', str(s['originalId'])],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )
    except Exception as e:
        log('play_song_list error: %s' % e)


def restore_music_after_voice(info, pending_post_action=None):
    """Re-attach mpv audio output and either run queued music action or resume."""
    if not MAPI.is_available():
        return
    if pending_post_action:
        kind = pending_post_action[0]
        MAPI._mpv_cmd('set_property', 'aid', 'auto', timeout=0.22)
        if kind == 'play_song':
            _, enc_id, orig_id = pending_post_action
            log('post-voice: playing song orig=%s' % orig_id)
            subprocess.Popen(
                [MAPI.NCM_BIN, 'play', '--song',
                 '--encrypted-id', str(enc_id),
                 '--original-id', str(orig_id)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        if kind == 'play_playlist':
            _, enc_id, orig_id = pending_post_action
            log('post-voice: playing playlist orig=%s' % orig_id)
            subprocess.Popen(
                [MAPI.NCM_BIN, 'play', '--playlist',
                 '--encrypted-id', str(enc_id),
                 '--original-id', str(orig_id)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        if kind == 'play_song_list':
            import threading
            _, songs = pending_post_action
            log('post-voice: playing %d songs' % len(songs))
            threading.Thread(target=_run_play_song_list, args=(songs,), daemon=True).start()
            return
        if kind in ('next', 'prev'):
            MAPI._mpv_cmd('set_property', 'pause', False, timeout=0.22)
            MAPI.send_action(kind)
            return
        if kind == 'resume':
            MAPI._mpv_cmd('set_property', 'pause', False, timeout=0.22)
            MAPI._bump_version()
            return
        if kind == 'pause':
            MAPI._mpv_cmd('set_property', 'pause', True, timeout=0.22)
            MAPI._bump_version()
            return

    if info.get('was_playing') and not info.get('user_changed_music'):
        MAPI._mpv_pipeline([
            ['set_property', 'aid', 'auto'],
            ['set_property', 'pause', False],
        ], timeout=0.25)
        log('resumed mpv playback')
    else:
        MAPI._mpv_cmd('set_property', 'aid', 'auto', timeout=0.20)


# ---------------------------------------------------------------------------
# Auto-discover Gemini Live model (when GEMINI_MODEL is not explicitly set)
# ---------------------------------------------------------------------------

def discover_live_model(api_key):
    """Query /v1beta/models to pick the best bidiGenerateContent model."""
    url = '%s?key=%s' % (MODELS_URL, api_key)
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'phoen-voice/1.0'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        live = []
        for m in (data.get('models') or []):
            methods = m.get('supportedGenerationMethods') or []
            if 'bidiGenerateContent' in methods:
                name = str(m.get('name') or '').replace('models/', '')
                if name:
                    live.append(name)
        if not live:
            return DEFAULT_FALLBACK_MODEL
        # Prefer newest native-audio flash model
        native = [n for n in live if 'native-audio' in n]
        if native:
            native.sort(reverse=True)
            return native[0]
        live.sort(reverse=True)
        return live[0]
    except Exception as e:
        log('model discovery failed (%s), using fallback %s' % (e, DEFAULT_FALLBACK_MODEL))
        return DEFAULT_FALLBACK_MODEL


# ---------------------------------------------------------------------------
# Local Tool Declarations & Execution (Function Calling)
# ---------------------------------------------------------------------------

TOOL_DECLARATIONS = [
    {
        'name': 'music_control',
        'description': (
            '控制设备上的网易云音乐播放器（播放/暂停、上一首、下一首、调节音量、查询当前歌曲）。'
        ),
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'action': {
                    'type': 'STRING',
                    'enum': ['pause', 'resume', 'toggle', 'next', 'prev',
                             'vol_up', 'vol_down', 'set_volume', 'status'],
                    'description': '要执行的播控动作',
                },
                'volume': {
                    'type': 'INTEGER',
                    'description': '当 action 为 set_volume 时指定 0 到 100 之间的音量百分比',
                },
            },
            'required': ['action'],
        },
    },
    {
        'name': 'music_play',
        'description': '按歌名或歌手在网易云音乐搜索并播放单曲。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'query': {
                    'type': 'STRING',
                    'description': '歌曲名或歌手+歌名，例如“周杰伦 晴天”',
                },
            },
            'required': ['query'],
        },
    },
    {
        'name': 'music_discover',
        'description': (
            '网易云音乐进阶点播：播放我的红心/喜欢歌单(favorite)、每日推荐(daily)、'
            '私人漫游/FM(fm)、按名称播放我的歌单(playlist)、或列出我的歌单(list_playlists)。'
        ),
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'mode': {
                    'type': 'STRING',
                    'enum': ['favorite', 'daily', 'fm', 'playlist', 'list_playlists'],
                    'description': '点播模式',
                },
                'playlist_name': {
                    'type': 'STRING',
                    'description': '当 mode 为 playlist 时要查找的歌单关键词',
                },
            },
            'required': ['mode'],
        },
    },
    {
        'name': 'music_like',
        'description': '给网易云音乐当前正在播放的歌曲点红心收藏(like)或取消红心(dislike)。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'action': {
                    'type': 'STRING',
                    'enum': ['like', 'dislike'],
                    'description': '收藏(like)或取消收藏(dislike)',
                },
            },
            'required': ['action'],
        },
    },
    {
        'name': 'switch_screen',
        'description': '切换设备桌面显示屏页面：clock(主时钟)、calendar(日历)、weather(天气)、agents(AI订阅额度)、music(音乐控制)。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'target': {
                    'type': 'STRING',
                    'enum': ['clock', 'calendar', 'weather', 'agents', 'music'],
                    'description': '目标页面名称',
                },
            },
            'required': ['target'],
        },
    },
    {
        'name': 'screen_control',
        'description': '控制设备屏幕亮度与开关屏：调亮(brightness_up)、调暗(brightness_down)、设指定亮度(brightness_set)、恢复自动光感(brightness_auto)、息屏/关屏(power_off)、亮屏(power_on)。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'cmd': {
                    'type': 'STRING',
                    'enum': ['brightness_up', 'brightness_down', 'brightness_set',
                             'brightness_auto', 'power_off', 'power_on'],
                    'description': '屏幕控制动作',
                },
                'level': {
                    'type': 'INTEGER',
                    'description': '当 cmd 为 brightness_set 时指定 5 到 100 之间的亮度百分比',
                },
            },
            'required': ['cmd'],
        },
    },
    {
        'name': 'get_device_info',
        'description': '查询设备实时信息：天气预报(weather)、AI订阅额度(agents)、当前音乐(music)、当前时间日期(time)、电量(battery)。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'topic': {
                    'type': 'STRING',
                    'enum': ['weather', 'agents', 'music', 'time', 'battery'],
                    'description': '要查询的信息主题',
                },
            },
            'required': ['topic'],
        },
    },
    {
        'name': 'set_timer',
        'description': '设置一个倒计时提醒，时间到了会在音箱响铃并在屏幕弹出提醒。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'seconds': {
                    'type': 'INTEGER',
                    'description': '倒计时总秒数（例如 5 分钟传 300）',
                },
                'label': {
                    'type': 'STRING',
                    'description': '提醒事项名称，例如“泡茶”“关火”',
                },
            },
            'required': ['seconds'],
        },
    },
    {
        'name': 'alarm_pomodoro',
        'description': (
            '定点闹钟与番茄钟管理：设置定点闹钟(set_alarm，传入 24 小时制 HH:MM)、'
            '开启番茄钟(start_pomodoro，默认专注 25 分钟+休息 5 分钟)、'
            '查询当前所有闹钟/倒计时/番茄钟(list)、或取消闹钟/倒计时(cancel)。'
        ),
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'action': {
                    'type': 'STRING',
                    'enum': ['set_alarm', 'start_pomodoro', 'list', 'cancel'],
                    'description': '要执行的动作',
                },
                'time_hhmm': {
                    'type': 'STRING',
                    'description': 'set_alarm 时的 24 小时制时刻，如 "08:00" 或 "21:30"',
                },
                'work_minutes': {
                    'type': 'INTEGER',
                    'description': 'start_pomodoro 时的专注分钟数，默认 25',
                },
                'break_minutes': {
                    'type': 'INTEGER',
                    'description': 'start_pomodoro 时的休息分钟数，默认 5',
                },
                'label': {
                    'type': 'STRING',
                    'description': '闹钟或番茄钟备注，或 cancel 时要取消的名称（传 "all" 取消全部）',
                },
            },
            'required': ['action'],
        },
    },
    {
        'name': 'doubao_agent',
        'description': (
            '委派任务给设备上常驻的豆包 CLI Agent（已接入飞书任务 $lark-task、云文档 $lark-doc、'
            '知识库 $lark-wiki、会议纪要 $lark-meeting、多维表格 $lark-base、笔记 $lark-markdown、'
            '云盘 $lark-drive、定时任务 $doubao-cron-scheduler、PPT/Word/PDF、浏览器自动化等 29 个技能与本地 MCP）。'
            '注意：音乐控制请勿使用本工具，直接用 music_* 工具即可。'
        ),
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'prompt': {
                    'type': 'STRING',
                    'description': '交给豆包 Agent 执行的清晰指令；需要时可在开头附加 $<skill-id>（如 $lark-task 查询今天的待办）',
                },
                'async_mode': {
                    'type': 'BOOLEAN',
                    'description': 'false=同步等待结果（适合查待办/查文档/记笔记等快速任务，超时会自动转后台）；true=直接后台运行（适合写长文档/做PPT/复杂耗时任务）',
                },
                'effort': {
                    'type': 'STRING',
                    'enum': ['low', 'medium', 'high'],
                    'description': '推理强度：日常快查用 low（默认），复杂写作或分析用 medium',
                },
                'new_session': {
                    'type': 'BOOLEAN',
                    'description': '是否开启全新豆包会话；默认 false（延续之前的上下文记忆）',
                },
            },
            'required': ['prompt'],
        },
    },
    {
        'name': 'doubao_agent_status',
        'description': '查询豆包 Agent 后台任务的运行状态或播报最近完成的任务结果。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'task_id': {
                    'type': 'STRING',
                    'description': '可选任务编号；不传则返回最近所有任务及最新结果',
                },
            },
        },
    },
    {
        'name': 'memory_remember',
        'description': (
            '将用户的长期事实、偏好、习惯、作息、称呼、设备信息等写入本地 Holographic 记忆库。'
            '如果返回值中出现 possible_conflicts 且新信息覆盖了旧信息，可再次调用并传入 replace_id 替换旧记忆。'
        ),
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'content': {
                    'type': 'STRING',
                    'description': '简洁完整的事实描述，例如“用户喜欢晚上听陈奕迅的歌”或“用户早上 7:30 起床”',
                },
                'entity': {
                    'type': 'STRING',
                    'description': '主体实体名称，如“用户”“音乐”“家里”“工作”“设备”',
                },
                'category': {
                    'type': 'STRING',
                    'enum': ['profile', 'preference', 'habit', 'fact', 'schedule', 'device', 'note'],
                    'description': '记忆分类',
                },
                'pinned': {
                    'type': 'BOOLEAN',
                    'description': '是否置顶为每次对话自动加载的核心偏好（默认 false）',
                },
                'replace_id': {
                    'type': 'INTEGER',
                    'description': '可选：要覆盖/替换的旧记忆 ID',
                },
            },
            'required': ['content'],
        },
    },
    {
        'name': 'memory_search',
        'description': '从本地 Holographic 记忆库检索与用户相关的历史事实、偏好、备忘或某实体关联记忆。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'query': {
                    'type': 'STRING',
                    'description': '检索关键词；留空则返回最近记忆列表',
                },
                'entity': {
                    'type': 'STRING',
                    'description': '可选：按实体精确/模糊关联查询',
                },
                'category': {
                    'type': 'STRING',
                    'enum': ['profile', 'preference', 'habit', 'fact', 'schedule', 'device', 'note'],
                    'description': '可选：限定记忆分类',
                },
                'limit': {
                    'type': 'INTEGER',
                    'description': '最多返回条数，默认 6',
                },
            },
        },
    },
    {
        'name': 'memory_forget',
        'description': '从本地 Holographic 记忆库删除/遗忘一条指定记忆（按 ID 或关键词匹配）。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {
                'fact_id': {
                    'type': 'INTEGER',
                    'description': '要遗忘的记忆 ID',
                },
                'query': {
                    'type': 'STRING',
                    'description': '没有 ID 时按关键词匹配最相近的一条记忆进行删除',
                },
            },
        },
    },
    {
        'name': 'end_conversation',
        'description': '当用户说“再见”“退下”“好了谢谢”或明确表示结束对话时调用，礼貌道别后自动挂断本次语音会话。',
        'parameters': {
            'type': 'OBJECT',
            'properties': {},
        },
    },
]


def _read_battery():
    for p in ('/sys/class/power_supply/qcom-battery/capacity',
              '/sys/class/power_supply/battery/capacity'):
        try:
            return int(open(p).read().strip())
        except Exception:
            continue
    return None


def _ncm_search_playable(query):
    """Search NetEase Cloud Music via ncm-cli and find first playable song."""
    if not os.path.exists(MAPI.NCM_BIN):
        return None, '未安装 ncm-cli'
    cmd = [
        MAPI.NCM_BIN, 'search', 'song',
        '--keyword', query,
        '--limit', '10',
        '--output', 'json',
        '--userInput', '语音点歌：%s' % query,
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=14)
    except subprocess.TimeoutExpired:
        return None, '搜索超时'
    raw = (p.stdout or '').strip()
    if '请求总量超限' in raw or '请求总量超限' in (p.stderr or ''):
        return None, '请求总量超限'
    # Parse JSON (ncm-cli may output leading log lines before JSON)
    data = None
    for idx in range(len(raw)):
        if raw[idx] in ('{', '['):
            try:
                data = json.loads(raw[idx:])
                break
            except Exception:
                continue
    if data is None:
        return None, '搜索结果解析失败'

    songs = []
    if isinstance(data, list):
        songs = data
    elif isinstance(data, dict):
        for path in (
            ('data', 'records'),
            ('records',),
            ('songs',),
            ('result', 'songs'),
            ('data', 'songs'),
            ('data', 'result', 'songs'),
            ('items',),
        ):
            cur = data
            for k in path:
                cur = cur.get(k) if isinstance(cur, dict) else None
            if isinstance(cur, list):
                songs = cur
                break

    playable = []
    for s in songs:
        if not isinstance(s, dict):
            continue
        vis = s.get('visible', True)
        pf = s.get('playFlag', True)
        if vis is False or pf is False:
            continue
        enc = s.get('encryptedId') or s.get('encrypted_id') or s.get('id')
        orig = s.get('originalId') or s.get('original_id')
        if enc and orig:
            name = str(s.get('name') or s.get('title') or query)
            artists = s.get('fullArtists') or s.get('artists') or s.get('artist') or s.get('ar') or ''
            if isinstance(artists, list):
                artists = ' / '.join(
                    a.get('name', str(a)) if isinstance(a, dict) else str(a)
                    for a in artists if a
                )
            playable.append({
                'name': name,
                'artist': str(artists),
                'encryptedId': str(enc),
                'originalId': str(orig),
            })

    if playable:
        # Prefer original tracks over cover versions ("原唱"/"翻唱") when available
        for item in playable:
            if '原唱' not in item['name'] and '翻唱' not in item['name']:
                return item, None
        return playable[0], None

    return None, '网易云端无可用音源或版权受限'


def _ncm_json(args, timeout=14):
    """Run an ncm-cli command and parse its JSON response."""
    if not os.path.exists(MAPI.NCM_BIN):
        return None, '未安装 ncm-cli'
    try:
        p = subprocess.run([MAPI.NCM_BIN] + list(args),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, '网易云请求超时'
    raw = (p.stdout or '').strip()
    err_txt = (p.stderr or '').strip()
    if '请求总量超限' in raw or '请求总量超限' in err_txt:
        return None, '请求总量超限'
    for idx in range(len(raw)):
        if raw[idx] in ('{', '['):
            try:
                return json.loads(raw[idx:]), None
            except Exception:
                continue
    return None, err_txt[:120] or '网易云响应解析失败'


def _extract_playable_songs(items):
    out = []
    for s in (items or []):
        if not isinstance(s, dict):
            continue
        if s.get('visible', True) is False or s.get('playFlag', True) is False:
            continue
        enc = s.get('encryptedId') or s.get('encrypted_id') or s.get('id')
        orig = s.get('originalId') or s.get('original_id')
        if enc and orig:
            artists = s.get('fullArtists') or s.get('artists') or s.get('artist') or ''
            if isinstance(artists, list):
                artists = ' / '.join(
                    a.get('name', str(a)) if isinstance(a, dict) else str(a)
                    for a in artists if a
                )
            out.append({
                'name': str(s.get('name') or s.get('title') or ''),
                'artist': str(artists),
                'encryptedId': str(enc),
                'originalId': str(orig),
            })
    return out


def _ncm_discover(mode, playlist_name=''):
    """Fetch favorite playlist, daily recommendations, FM, or named playlist."""
    if mode == 'favorite':
        data, err = _ncm_json(['user', 'favorite', '--output', 'json',
                               '--userInput', '语音播放我的红心歌单'])
        if err or not isinstance(data, dict):
            return None, err or '获取红心歌单失败'
        pl = data.get('data') if isinstance(data.get('data'), dict) else data
        enc = pl.get('id') or pl.get('encryptedId')
        orig = pl.get('originalId')
        if not (enc and orig):
            return None, '未找到红心歌单 ID'
        return {
            'kind': 'playlist',
            'name': str(pl.get('name') or '我喜欢的音乐'),
            'count': int(pl.get('trackCount') or 0),
            'encryptedId': str(enc),
            'originalId': str(orig),
        }, None

    if mode == 'daily':
        data, err = _ncm_json(['recommend', 'daily', '--limit', '20', '--output', 'json',
                               '--userInput', '语音播放每日推荐'])
        if err:
            return None, err
        raw_list = data.get('data') if isinstance(data, dict) else data
        if isinstance(raw_list, dict):
            raw_list = raw_list.get('records') or raw_list.get('songs') or []
        songs = _extract_playable_songs(raw_list)
        if not songs:
            return None, '每日推荐暂无可播放音源'
        return {'kind': 'songs', 'songs': songs, 'label': '每日推荐'}, None

    if mode == 'fm':
        data, err = _ncm_json(['recommend', 'fm', '--output', 'json',
                               '--userInput', '语音播放私人漫游'])
        if err:
            return None, err
        raw_list = data.get('data') if isinstance(data, dict) else data
        if isinstance(raw_list, dict):
            raw_list = raw_list.get('records') or raw_list.get('songs') or []
        songs = _extract_playable_songs(raw_list)
        if not songs:
            return None, '私人漫游暂无可播放曲目'
        return {'kind': 'songs', 'songs': songs, 'label': '私人漫游'}, None

    if mode in ('playlist', 'list_playlists'):
        pls = []
        for cmd in (
            ['playlist', 'created', '--limit', '30', '--output', 'json', '--userInput', '查询我的歌单'],
            ['playlist', 'collected', '--limit', '30', '--output', 'json', '--userInput', '查询收藏歌单'],
        ):
            data, err = _ncm_json(cmd)
            if err or not data:
                continue
            d = data.get('data') if isinstance(data, dict) else data
            if isinstance(d, dict):
                d = d.get('records') or d.get('playlists') or []
            if isinstance(d, list):
                for item in d:
                    if isinstance(item, dict) and (item.get('id') or item.get('encryptedId')) and item.get('originalId'):
                        pls.append({
                            'name': str(item.get('name') or ''),
                            'count': int(item.get('trackCount') or 0),
                            'encryptedId': str(item.get('id') or item.get('encryptedId')),
                            'originalId': str(item.get('originalId')),
                        })
        if mode == 'list_playlists':
            return {'kind': 'list', 'playlists': [p['name'] for p in pls[:12]]}, None

        q = (playlist_name or '').strip().lower()
        for p in pls:
            if q and q in p['name'].lower():
                return {'kind': 'playlist', **p}, None
        # Fallback: search public playlists if not in user's own list
        if q:
            data, err = _ncm_json(['search', 'playlist', '--keyword', playlist_name,
                                   '--limit', '5', '--output', 'json',
                                   '--userInput', '搜索歌单：' + playlist_name])
            if not err and isinstance(data, dict):
                d = data.get('data') or {}
                recs = d.get('records') or d.get('playlists') or (d if isinstance(d, list) else [])
                for item in recs:
                    if isinstance(item, dict) and (item.get('id') or item.get('encryptedId')) and item.get('originalId'):
                        return {
                            'kind': 'playlist',
                            'name': str(item.get('name') or playlist_name),
                            'count': int(item.get('trackCount') or 0),
                            'encryptedId': str(item.get('id') or item.get('encryptedId')),
                            'originalId': str(item.get('originalId')),
                        }, None
        return None, '未找到名为「%s」的歌单' % playlist_name

    return None, '不支持的点播模式'


def _ncm_like_current(action='like'):
    """Like or dislike the currently playing track via ncm-cli song like/dislike."""
    q = MAPI._read_queue_file() or {}
    items = q.get('items') or []
    idx = int(q.get('currentIndex', -1))
    if not (0 <= idx < len(items)):
        return {'ok': False, 'error': '当前没有正在播放的歌曲'}
    cur = items[idx]
    enc = cur.get('encryptedId') or cur.get('id')
    title = str(cur.get('title') or '当前歌曲')
    if not enc:
        return {'ok': False, 'error': '未获取到当前歌曲 ID'}
    sub = 'dislike' if action == 'dislike' else 'like'
    data, err = _ncm_json([
        'song', sub, '--songId', str(enc), '--output', 'json',
        '--userInput', ('取消收藏：' if sub == 'dislike' else '红心收藏：') + title,
    ])
    if err:
        return {'ok': False, 'error': err}
    return {'ok': True, 'action': sub, 'title': title}


def _get_weather_summary():
    # Find configured weather element from current layout so city matches!
    wx_el = None
    try:
        with open(LAYOUT_PATH) as f:
            lay = L.normalize(json.load(f))
        for scr in lay.get('screens') or []:
            for o in ('landscape', 'portrait'):
                for e in (scr.get(o) or {}).get('elements') or []:
                    if e.get('type') == 'weather':
                        wx_el = e
                        break
                if wx_el:
                    break
            if wx_el:
                break
    except Exception:
        pass
    wx = WAPI.get_weather(wx_el, blocking=True)
    if not wx:
        return {'ok': False, 'error': '暂无天气数据'}
    cur = wx.get('current') or {}
    cond, _ = WAPI.weather_meta(cur.get('code', 0), cur.get('is_day', 1), 'zh')
    daily = []
    for d in (wx.get('daily') or [])[:3]:
        dc, _ = WAPI.weather_meta(d.get('code', 0), 1, 'zh')
        daily.append({
            'date': d.get('date'),
            'cond': dc,
            'low': d.get('tmin'),
            'high': d.get('tmax'),
        })
    return {
        'ok': True,
        'city': wx.get('city'),
        'temp_c': cur.get('temp'),
        'condition': cond,
        'humidity': cur.get('humidity'),
        'wind_kmh': cur.get('wind'),
        'forecast_3d': daily,
    }


def _get_agents_summary():
    snap = AAPI.get_agents_data()
    subs = []
    for s in (snap.get('subscriptions') or []):
        lims = [
            '%s 已用 %.0f%%' % (lim.get('label', ''), float(lim.get('used_pct', 0)))
            for lim in (s.get('limits') or [])
        ]
        subs.append({'name': s.get('name'), 'plan': s.get('plan'), 'limits': lims})
    bals = [
        {'name': b.get('name'), 'amount': b.get('display') or b.get('amount')}
        for b in (snap.get('balances') or [])
    ]
    return {
        'ok': True,
        'today_tokens': AAPI.format_tokens(int(snap.get('today_tokens') or 0)),
        'today_prompts': int(snap.get('today_prompts') or 0),
        'subscriptions': subs,
        'balances': bals,
    }


# ---------------------------------------------------------------------------
# Local Chinese Wake Word Engine (sherpa-onnx KWS + pypinyin)
# ---------------------------------------------------------------------------

def _load_kws_tokens(model_dir):
    toks = set()
    p = os.path.join(model_dir, 'tokens.txt')
    try:
        with open(p, encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split()
                if parts:
                    toks.add(parts[0])
    except Exception:
        pass
    return toks


_TONE3_TO_TONE2 = str.maketrans('ǎěǐǒǔǚ', 'áéíóúǘ')


def _is_tone3(tok):
    return any(ch in tok for ch in 'ǎěǐǒǔǚ')


def zh_phrase_to_kws_lines(phrase, valid_tokens):
    """Convert a Chinese phrase like '你好小屏' to WenetSpeech KWS line(s),
    automatically including natural Mandarin tone-3 sandhi variants (e.g.
    你好 -> ní hǎo) so spoken wake words trigger reliably."""
    phrase = phrase.strip()
    if not phrase:
        return []
    # Allow explicit pre-tokenized line (e.g. "n ǐ h ǎo @你好")
    if '@' in phrase and ' ' in phrase:
        return [phrase]

    from pypinyin import Style, pinyin

    inits = pinyin(phrase, style=Style.INITIALS, strict=False)
    finals = pinyin(phrase, style=Style.FINALS_TONE, strict=False)
    finals_plain = pinyin(phrase, style=Style.FINALS, strict=False)
    syllables = []
    for ini, fin, fpl in zip(inits, finals, finals_plain):
        i_tok = (ini[0] or '').strip()
        f_tok = (fin[0] or '').strip()
        fp_tok = (fpl[0] or '').strip()
        i_out = i_tok if (i_tok and i_tok in valid_tokens) else ''
        f_out = ''
        if f_tok:
            if f_tok in valid_tokens:
                f_out = f_tok
            elif f_tok.replace('ü', 'v') in valid_tokens:
                f_out = f_tok.replace('ü', 'v')
            elif fp_tok in valid_tokens:
                f_out = fp_tok
            else:
                log('wake word token not in vocab: phrase=%s token=%s' % (phrase, f_tok))
                return []
        if i_out or f_out:
            syllables.append((i_out, f_out))

    if len(syllables) < 2:
        return []

    def _fmt(syls):
        parts = []
        for i_o, f_o in syls:
            if i_o:
                parts.append(i_o)
            if f_o:
                parts.append(f_o)
        return '%s @%s' % (' '.join(parts), phrase)

    # Generate citation + tone-3 sandhi variants whenever adjacent 3rd tones occur
    variants = [syllables]
    t3_pairs = [idx for idx in range(len(syllables) - 1)
                if _is_tone3(syllables[idx][1]) and _is_tone3(syllables[idx + 1][1])]
    if t3_pairs:
        # Variant A: shift every first syllable of a tone-3 pair to tone 2
        v_all = list(syllables)
        for idx in t3_pairs:
            t2 = v_all[idx][1].translate(_TONE3_TO_TONE2)
            if t2 in valid_tokens:
                v_all[idx] = (v_all[idx][0], t2)
        variants.append(v_all)
        # Variant B: shift only the first syllable (e.g. 你好小 -> ní hǎo xiǎo)
        if len(t3_pairs) > 1:
            v_first = list(syllables)
            idx0 = t3_pairs[0]
            t2 = v_first[idx0][1].translate(_TONE3_TO_TONE2)
            if t2 in valid_tokens:
                v_first[idx0] = (v_first[idx0][0], t2)
                variants.append(v_first)
            v_second = list(syllables)
            idx1 = t3_pairs[1]
            t2 = v_second[idx1][1].translate(_TONE3_TO_TONE2)
            if t2 in valid_tokens:
                v_second[idx1] = (v_second[idx1][0], t2)
                variants.append(v_second)

    lines = []
    seen = set()
    for v in variants:
        line = _fmt(v)
        if line not in seen:
            seen.add(line)
            lines.append(line)
    return lines


def build_kws_spotter(model_dir, wake_words_csv, score=2.0, threshold=0.20):
    """Initialize sherpa_onnx.KeywordSpotter from Chinese wake words CSV.

    Returns ``(kws, active_phrases)`` or ``(None, [])`` if unavailable.
    """
    try:
        import sherpa_onnx
    except ImportError:
        log('sherpa_onnx not installed; wake word disabled')
        return None, []

    if not os.path.isdir(model_dir):
        log('KWS model dir missing (%s); wake word disabled' % model_dir)
        return None, []

    tokens_path = os.path.join(model_dir, 'tokens.txt')
    enc = os.path.join(model_dir, 'encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx')
    dec = os.path.join(model_dir, 'decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx')
    joi = os.path.join(model_dir, 'joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx')
    for p in (tokens_path, enc, dec, joi):
        if not os.path.exists(p):
            log('KWS model file missing (%s); wake word disabled' % p)
            return None, []

    valid_tokens = _load_kws_tokens(model_dir)
    phrases = [w.strip() for w in (wake_words_csv or '').replace('，', ',').split(',') if w.strip()]
    lines = []
    accepted = []
    for ph in phrases:
        plines = zh_phrase_to_kws_lines(ph, valid_tokens)
        if plines:
            lines.extend(plines)
            accepted.append(ph)
    if not lines:
        log('no valid wake words parsed from %r; wake word disabled' % wake_words_csv)
        return None, []

    with open(WAKE_KEYWORDS_PATH, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')

    kws = sherpa_onnx.KeywordSpotter(
        tokens=tokens_path,
        encoder=enc,
        decoder=dec,
        joiner=joi,
        num_threads=1,
        keywords_file=WAKE_KEYWORDS_PATH,
        keywords_score=float(score),
        keywords_threshold=float(threshold),
        provider='cpu',
    )
    return kws, accepted


# ---------------------------------------------------------------------------
# Voice Assistant Service (Event Loop + Session Manager)
# ---------------------------------------------------------------------------

class VoiceDaemon:
    def __init__(self, loop):
        self.loop = loop
        self.api_key = ''
        self.model = ''
        self.voice_name = 'Aoede'
        self.idle_timeout = 25.0
        self.echo_guard = True
        self.audio_in = 'hw:0,1'
        self.wake_enabled = True
        self.wake_words = DEFAULT_WAKE_WORDS
        self.wake_score = 2.0
        self.wake_threshold = 0.20
        self.kws_model_dir = DEFAULT_KWS_MODEL_DIR
        self.kws = None
        self.kws_phrases = []
        self.session_task = None
        self.session_stop = None
        self.session_active = asyncio.Event()
        self.wake_mic_released = asyncio.Event()
        self.wake_mic_released.set()
        self.last_key_ts = 0.0
        self.jobs = {}
        self._job_seq = 0
        self.doubao_tasks = {}
        self._doubao_seq = 0
        self.doubao_session_id = self._load_doubao_session()

    def reload_config(self):
        load_env_file(ENV_FILE)
        self.api_key = os.environ.get('GEMINI_API_KEY', '').strip()
        self.model = os.environ.get('GEMINI_MODEL', '').strip()
        self.voice_name = os.environ.get('GEMINI_VOICE', 'Aoede').strip() or 'Aoede'
        try:
            self.idle_timeout = max(8.0, float(os.environ.get('GEMINI_IDLE_TIMEOUT', '25')))
        except Exception:
            self.idle_timeout = 25.0
        self.echo_guard = os.environ.get('GEMINI_ECHO_GUARD', '1') not in ('0', 'false', 'no')
        self.audio_in = os.environ.get('GEMINI_AUDIO_IN', 'hw:0,1').strip() or 'hw:0,1'
        self.wake_enabled = os.environ.get('GEMINI_WAKE_ENABLED', '1') not in ('0', 'false', 'no', 'off')
        self.wake_words = os.environ.get('GEMINI_WAKE_WORDS', DEFAULT_WAKE_WORDS).strip()
        try:
            self.wake_score = float(os.environ.get('GEMINI_WAKE_SCORE', '2.0'))
        except Exception:
            self.wake_score = 2.0
        try:
            self.wake_threshold = float(os.environ.get('GEMINI_WAKE_THRESHOLD', '0.20'))
        except Exception:
            self.wake_threshold = 0.20
        self.kws_model_dir = os.environ.get('GEMINI_KWS_MODEL_DIR', DEFAULT_KWS_MODEL_DIR).strip()

    def _on_key_readable(self, fd, dev_name):
        try:
            data = os.read(fd, 24 * 32)
        except BlockingIOError:
            return
        except Exception:
            return
        now = time.time()
        for i in range(0, len(data) - 23, 24):
            _, _, etype, code, val = struct.unpack_from('<qqHHi', data, i)
            if etype == 1 and code in (KEY_VOLUMEUP, KEY_VOLUMEDOWN) and val == 1:
                if (now - self.last_key_ts) >= KEY_DEBOUNCE:
                    self.last_key_ts = now
                    kname = 'VOL_UP' if code == KEY_VOLUMEUP else 'VOL_DOWN'
                    log('button %s (%s)' % (kname, dev_name))
                    self.toggle_session(trigger='button:%s' % kname)

    def toggle_session(self, trigger='manual'):
        if self.session_task is not None and not self.session_task.done():
            log('stopping active voice session (%s)' % trigger)
            if self.session_stop is not None:
                self.session_stop.set()
            return
        self.start_session(trigger=trigger)

    def start_session(self, trigger='manual'):
        if self.session_task is not None and not self.session_task.done():
            return
        self.reload_config()
        if not self.api_key:
            log('GEMINI_API_KEY not configured! Run: sudo phoen-voice-setup')
            write_voice_state(True, 'error',
                              error='未配置 Gemini Key，请运行 phoen-voice-setup')
            self.loop.create_task(self._clear_error_soon())
            return
        self.session_active.set()
        self.session_stop = asyncio.Event()
        self.session_task = self.loop.create_task(
            self._run_session(self.session_stop, trigger=trigger)
        )

    async def _wake_loop(self, stop_all):
        """Continuous streaming sherpa-onnx wake word listener (~2-3% total CPU).

        Creates a fresh KWS stream each time capture starts/resumes so there is
        never stale decoder state or RMS-gate dropped syllables across sessions.
        """
        import numpy as np

        kws_chunk = 3200  # 100 ms at 16 kHz S16_LE mono

        while not stop_all.is_set():
            # Wait while a Gemini Live session is using the microphone
            if self.session_active.is_set():
                self.wake_mic_released.set()
                await asyncio.sleep(0.15)
                continue

            self.wake_mic_released.clear()
            rec = None
            detected_kw = ''
            try:
                stream = self.kws.create_stream()

                def _feed_one(arr):
                    stream.accept_waveform(IN_RATE, arr)
                    while self.kws.is_ready(stream):
                        self.kws.decode_stream(stream)
                        res = self.kws.get_result(stream)
                        if res:
                            return res
                    return ''

                rec = await asyncio.create_subprocess_exec(
                    'arecord', '-D', self.audio_in,
                    '-f', 'S16_LE', '-r', str(IN_RATE), '-c', '1',
                    '-t', 'raw', '--buffer-time=80000', '-q',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                log('wake listener active')

                while not stop_all.is_set() and not self.session_active.is_set():
                    try:
                        chunk = await asyncio.wait_for(
                            rec.stdout.readexactly(kws_chunk), timeout=0.4
                        )
                    except asyncio.TimeoutError:
                        if rec.returncode is not None:
                            break
                        continue
                    except asyncio.IncompleteReadError:
                        break

                    if self.session_active.is_set() or stop_all.is_set():
                        break

                    samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) * (1.0 / 32768.0)
                    hit = await self.loop.run_in_executor(None, _feed_one, samples)
                    if hit:
                        detected_kw = hit
                        log('wake word detected: %s' % hit)
                        # Mark session active so capture closes cleanly before Gemini starts
                        self.session_active.set()
                        break

                if not detected_kw and not self.session_active.is_set() and rec.returncode not in (None, 0):
                    err = ''
                    try:
                        err = (await rec.stderr.read()).decode('utf-8', 'replace').strip()
                    except Exception:
                        pass
                    if err:
                        log('wake arecord exited (%s): %s' % (rec.returncode, err))
            except Exception as e:
                log('wake loop error: %s' % e)
                await asyncio.sleep(1.0)
            finally:
                if rec is not None and rec.returncode is None:
                    try:
                        rec.terminate()
                        await asyncio.wait_for(rec.wait(), timeout=0.8)
                    except Exception:
                        try:
                            rec.kill()
                        except Exception:
                            pass
                self.wake_mic_released.set()

            # If wake loop exited due to a wake word detection, start Gemini Live now
            if (detected_kw
                    and not stop_all.is_set()
                    and (self.session_task is None or self.session_task.done())):
                self.start_session(trigger='wake:%s' % detected_kw)
            await asyncio.sleep(0.35)

    async def _clear_error_soon(self):
        await asyncio.sleep(4.0)
        if self.session_task is None or self.session_task.done():
            write_voice_state(False, 'idle')

    def _save_alarms(self):
        """Persist active fixed-time alarms so they survive service restarts."""
        now = time.time()
        saved = []
        for j in self.jobs.values():
            if j.get('kind') == 'alarm' and j.get('fire_ts', 0) > now + 2:
                saved.append({
                    'label': j.get('label', ''),
                    'fire_ts': j['fire_ts'],
                    'hhmm': j.get('hhmm', ''),
                })
        try:
            os.makedirs(os.path.dirname(ALARMS_PATH), exist_ok=True)
            _atomic_write_json(ALARMS_PATH, saved)
        except Exception:
            pass

    def _load_saved_alarms(self):
        if not os.path.exists(ALARMS_PATH):
            return
        try:
            items = json.load(open(ALARMS_PATH))
        except Exception:
            return
        now = time.time()
        changed = False
        for it in (items or []):
            fts = float(it.get('fire_ts') or 0)
            if fts > now + 2:
                self._schedule_job(
                    kind='alarm',
                    delay=fts - now,
                    label=str(it.get('label') or '闹钟'),
                    hhmm=str(it.get('hhmm') or ''),
                    persist=False,
                )
            else:
                changed = True
        if changed:
            self._save_alarms()

    def _schedule_job(self, kind, delay, label='', hhmm='', extra=None, persist=True):
        delay = max(1.0, min(86400.0 * 7, float(delay)))
        self._job_seq += 1
        jid = self._job_seq
        fire_ts = time.time() + delay

        async def _job_coro():
            log('%s #%d scheduled in %.0fs (%s)' % (kind, jid, delay, label or hhmm))
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            finally:
                self.jobs.pop(jid, None)
                if kind == 'alarm':
                    self._save_alarms()

            log('%s #%d fired: %s' % (kind, jid, label or hhmm))
            while self.session_active.is_set():
                await asyncio.sleep(0.5)
            self.session_active.set()
            try:
                await asyncio.wait_for(self.wake_mic_released.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                pass
            music_info = suspend_music_for_voice()
            await asyncio.sleep(0.18)

            chime = CHIME_ALARM if kind == 'alarm' else CHIME_TIMER
            if kind == 'alarm':
                msg = '⏰ 闹钟 %s：%s' % (hhmm, label or '时间到了')
            elif kind == 'pomodoro_work':
                brk = int((extra or {}).get('break_minutes', 5))
                msg = '🍅 专注完成（%s），休息 %d 分钟！' % (label or '番茄钟', brk)
            elif kind == 'pomodoro_break':
                msg = '🍅 休息结束，准备开始下一轮专注！'
            else:
                msg = '⏰ 倒计时结束：%s' % (label or '时间到了')

            write_voice_state(True, 'tool', assistant_text=msg)
            try:
                await play_one_shot_pcm(chime)
            finally:
                await asyncio.sleep(0.15)
                restore_music_after_voice(music_info)
                self.session_active.clear()
                await asyncio.sleep(4.5)
                if not self.session_active.is_set():
                    write_voice_state(False, 'idle')

            # Automatically kick off Pomodoro break phase after work finishes
            if kind == 'pomodoro_work':
                brk_min = int((extra or {}).get('break_minutes', 5))
                if brk_min > 0:
                    self._schedule_job(
                        kind='pomodoro_break',
                        delay=brk_min * 60,
                        label=label or '番茄钟休息',
                        persist=False,
                    )

        task = self.loop.create_task(_job_coro())
        self.jobs[jid] = {
            'id': jid,
            'kind': kind,
            'label': label,
            'hhmm': hhmm,
            'fire_ts': fire_ts,
            'task': task,
            'extra': extra or {},
        }
        if kind == 'alarm' and persist:
            self._save_alarms()
        return self.jobs[jid]

    def _schedule_timer(self, seconds, label):
        return self._schedule_job('timer', max(1, int(seconds)), label=label or '提醒', persist=False)

    def _list_jobs(self):
        now = time.time()
        out = []
        for j in sorted(self.jobs.values(), key=lambda x: x['fire_ts']):
            rem = max(0, int(round(j['fire_ts'] - now)))
            ft = datetime.datetime.fromtimestamp(j['fire_ts']).strftime('%H:%M')
            out.append({
                'kind': j['kind'],
                'label': j['label'] or j['hhmm'],
                'fire_at': ft,
                'remaining_seconds': rem,
            })
        return out

    def _cancel_jobs(self, target=''):
        t = (target or '').strip().lower()
        cancelled = []
        for jid, j in list(self.jobs.items()):
            lbl = (j.get('label') or '').lower()
            hhmm = (j.get('hhmm') or '').lower()
            if (not t or t in ('all', '全部', '所有')
                    or t in lbl or t in hhmm or t in j.get('kind', '')):
                j['task'].cancel()
                self.jobs.pop(jid, None)
                cancelled.append(j.get('label') or j.get('hhmm') or j.get('kind'))
        self._save_alarms()
        return cancelled

    # ------------------------------------------------------------------
    # Doubao CLI Agent Delegation (Hermes-style sync + background worker)
    # ------------------------------------------------------------------

    def _load_doubao_session(self):
        try:
            data = json.load(open(DOUBAO_STATE_PATH))
            return str(data.get('session_id') or '').strip()
        except Exception:
            return ''

    def _save_doubao_session(self, sid):
        if not sid:
            return
        self.doubao_session_id = str(sid)
        try:
            os.makedirs(DOUBAO_WORKDIR, exist_ok=True)
            _atomic_write_json(DOUBAO_STATE_PATH, {
                'session_id': self.doubao_session_id,
                'updated_at': time.time(),
            })
        except Exception:
            pass

    async def _invoke_doubao_once(self, prompt, session_id='', effort='low', timeout=240.0):
        if not os.path.exists(DOUBAO_BIN):
            return {'ok': False, 'error': '未找到 doubao CLI (%s)' % DOUBAO_BIN}
        os.makedirs(DOUBAO_WORKDIR, exist_ok=True)
        eff = effort if effort in ('low', 'medium', 'high') else 'low'

        async def _run_cmd(sid):
            cmd = [DOUBAO_BIN, '-C', DOUBAO_WORKDIR]
            if sid:
                cmd.extend(['--resume', str(sid)])
            cmd.extend(['-p', prompt, '--effort', eff, '--output-format', 'json'])
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return proc.returncode, '', 'doubao 执行超时'
            return (
                proc.returncode,
                out_b.decode('utf-8', 'replace'),
                err_b.decode('utf-8', 'replace'),
            )

        rc, out_s, err_s = await _run_cmd(session_id)
        # If resuming an expired/deleted session failed, retry once fresh
        if rc != 0 and session_id:
            log('doubao --resume %s failed (rc=%s), retrying fresh session' % (session_id, rc))
            rc, out_s, err_s = await _run_cmd('')

        # Extract final {"type":"result", ...} JSON line (ignore [cli-chat] logs)
        parsed = None
        for line in reversed((out_s + '\n' + err_s).splitlines()):
            s = line.strip()
            if s.startswith('{') and '"type":"result"' in s.replace(' ', ''):
                try:
                    obj = json.loads(s)
                    if obj.get('type') == 'result':
                        parsed = obj
                        break
                except Exception:
                    continue

        if parsed:
            sid = parsed.get('session_id') or ''
            if sid:
                self._save_doubao_session(sid)
            res_obj = parsed.get('result')
            if isinstance(res_obj, dict):
                text = str(res_obj.get('content') or res_obj.get('text') or '').strip()
            else:
                text = str(res_obj or '').strip()
            is_err = bool(parsed.get('is_error')) or parsed.get('subtype') == 'error'
            if is_err:
                return {'ok': False, 'error': text or '豆包返回错误', 'session_id': sid}
            return {
                'ok': True,
                'content': text[:2400],
                'session_id': sid,
            }

        # Fallback: strip [cli-chat] lines if plain text returned
        clean_lines = [
            ln.strip() for ln in out_s.splitlines()
            if ln.strip() and not ln.strip().startswith('[cli-chat]')
        ]
        if rc == 0 and clean_lines:
            return {'ok': True, 'content': '\n'.join(clean_lines)[-2400:]}
        err_clean = [
            ln.strip() for ln in err_s.splitlines()
            if ln.strip() and not ln.strip().startswith('[cli-chat]')
        ]
        return {
            'ok': False,
            'error': (' '.join(err_clean) or '豆包执行失败 (rc=%s)' % rc)[:240],
        }

    async def _notify_doubao_done(self, task_rec):
        """Play a gentle chime and show a brief HUD toast when async task finishes."""
        # Wait if a live voice session is currently active
        while self.session_active.is_set():
            await asyncio.sleep(0.6)
        self.session_active.set()
        try:
            await asyncio.wait_for(self.wake_mic_released.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            pass
        music_info = suspend_music_for_voice()
        await asyncio.sleep(0.18)
        summary = (task_rec.get('result') or task_rec.get('error') or '已完成').replace('\n', ' ')
        prefix = '🤖 豆包完成：' if task_rec.get('status') == 'done' else '⚠️ 豆包失败：'
        write_voice_state(True, 'tool', assistant_text=prefix + summary[:90])
        try:
            await play_one_shot_pcm(CHIME_START if task_rec.get('status') == 'done' else CHIME_ERROR)
        finally:
            await asyncio.sleep(0.15)
            restore_music_after_voice(music_info)
            self.session_active.clear()
            await asyncio.sleep(5.0)
            if not self.session_active.is_set():
                write_voice_state(False, 'idle')

    async def _dispatch_doubao(self, prompt, async_mode=False, effort='low', new_session=False):
        self._doubao_seq += 1
        tid = 'db-%d' % self._doubao_seq
        sid = '' if new_session else self.doubao_session_id
        rec = {
            'id': tid,
            'prompt': prompt,
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'result': '',
            'error': '',
            'notify_on_done': bool(async_mode),
        }
        self.doubao_tasks[tid] = rec
        # Keep recent 15 tasks
        if len(self.doubao_tasks) > 15:
            oldest = sorted(self.doubao_tasks.keys(), key=lambda k: self.doubao_tasks[k]['started_at'])[0]
            self.doubao_tasks.pop(oldest, None)

        async def _worker():
            log('doubao task %s started (effort=%s, resume=%s)' % (tid, effort, bool(sid)))
            res = await self._invoke_doubao_once(prompt, session_id=sid, effort=effort)
            rec['finished_at'] = time.time()
            if res.get('ok'):
                rec['status'] = 'done'
                rec['result'] = res.get('content') or ''
                log('doubao task %s done (%.1fs, %d chars)'
                    % (tid, rec['finished_at'] - rec['started_at'], len(rec['result'])))
            else:
                rec['status'] = 'error'
                rec['error'] = res.get('error') or '执行失败'
                log('doubao task %s error: %s' % (tid, rec['error']))
            if rec.get('notify_on_done'):
                await self._notify_doubao_done(rec)
            return res

        task = self.loop.create_task(_worker())
        rec['_task'] = task

        if async_mode:
            return {
                'ok': True,
                'status': 'running_in_background',
                'task_id': tid,
                'note': '已交给豆包 Agent 在后台执行，完成后会自动响铃并在屏幕提醒。',
            }

        # Sync mode: wait up to 38s; if still running, seamlessly promote to background!
        try:
            res = await asyncio.wait_for(asyncio.shield(task), timeout=38.0)
            return {
                'ok': bool(res.get('ok')),
                'task_id': tid,
                'status': 'done' if res.get('ok') else 'error',
                'content': res.get('content', ''),
                'error': res.get('error', ''),
            }
        except asyncio.TimeoutError:
            rec['notify_on_done'] = True
            log('doubao task %s exceeded 38s sync wait -> promoted to background' % tid)
            return {
                'ok': True,
                'task_id': tid,
                'status': 'moved_to_background',
                'note': '豆包仍在处理中，已自动转到后台继续执行，完成后会自动提醒你。',
            }

    async def _exec_tool(self, name, args, music_info, session_ctx):
        args = args or {}
        log('tool call: %s(%s)' % (name, json.dumps(args, ensure_ascii=False)))

        if name == 'switch_screen':
            target = str(args.get('target') or 'clock')
            send_screen_cmd('switch_screen', target=target)
            return {'ok': True, 'screen': target}

        if name == 'screen_control':
            cmd = str(args.get('cmd') or '')
            lvl = args.get('level')
            if cmd == 'power_off':
                session_ctx['post_screen_cmd'] = ('screen_control', {'cmd': 'power_off'})
                session_ctx['end_after_turn'] = True
                return {'ok': True, 'cmd': 'power_off', 'note': '简短道别后会自动关屏'}
            if cmd in ('power_on', 'brightness_up', 'brightness_down',
                       'brightness_set', 'brightness_auto'):
                extra = {'cmd': cmd}
                if lvl is not None:
                    extra['level'] = int(lvl)
                send_screen_cmd('screen_control', **extra)
                return {'ok': True, **extra}
            return {'ok': False, 'error': 'unknown screen_control cmd'}

        if name == 'music_discover':
            mode = str(args.get('mode') or 'daily')
            pl_name = str(args.get('playlist_name') or '').strip()
            res, err = await self.loop.run_in_executor(None, _ncm_discover, mode, pl_name)
            if err or not res:
                return {'ok': False, 'error': err or '获取失败'}
            if res['kind'] == 'list':
                return {'ok': True, 'playlists': res['playlists']}
            music_info['user_changed_music'] = True
            session_ctx['end_after_turn'] = True
            send_screen_cmd('switch_screen', target='music')
            if res['kind'] == 'playlist':
                session_ctx['pending_post_action'] = (
                    'play_playlist', res['encryptedId'], res['originalId']
                )
                return {
                    'ok': True,
                    'playlist': res['name'],
                    'track_count': res['count'],
                    'note': '已找到歌单，请简短告知用户即将开始播放。',
                }
            songs = res['songs']
            session_ctx['pending_post_action'] = ('play_song_list', songs)
            return {
                'ok': True,
                'source': res['label'],
                'first_song': '%s - %s' % (songs[0]['name'], songs[0]['artist']),
                'count': len(songs),
                'note': '已准备好曲目列表，请简短告知用户即将开始播放。',
            }

        if name == 'music_like':
            act = str(args.get('action') or 'like')
            return await self.loop.run_in_executor(None, _ncm_like_current, act)

        if name == 'alarm_pomodoro':
            act = str(args.get('action') or 'list')
            lbl = str(args.get('label') or '').strip()
            if act == 'list':
                return {'ok': True, 'items': self._list_jobs()}
            if act == 'cancel':
                removed = self._cancel_jobs(lbl)
                return {'ok': True, 'cancelled': removed, 'count': len(removed)}
            if act == 'set_alarm':
                hhmm = str(args.get('time_hhmm') or '').strip()
                try:
                    hh, mm = [int(x) for x in hhmm.replace('：', ':').split(':')[:2]]
                    assert 0 <= hh <= 23 and 0 <= mm <= 59
                except Exception:
                    return {'ok': False, 'error': '时间格式无效，请提供 24 小时制 HH:MM'}
                now_dt = datetime.datetime.now()
                target_dt = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
                if target_dt <= now_dt:
                    target_dt += datetime.timedelta(days=1)
                delay = (target_dt - now_dt).total_seconds()
                norm_hhmm = '%02d:%02d' % (hh, mm)
                self._schedule_job('alarm', delay, label=lbl or '闹钟', hhmm=norm_hhmm)
                day_txt = '今天' if target_dt.date() == now_dt.date() else '明天'
                return {
                    'ok': True,
                    'alarm': '%s %s' % (day_txt, norm_hhmm),
                    'label': lbl or '闹钟',
                }
            if act == 'start_pomodoro':
                work_m = max(1, min(180, int(args.get('work_minutes') or 25)))
                break_m = max(0, min(60, int(args.get('break_minutes') or 5)))
                self._schedule_job(
                    'pomodoro_work', work_m * 60,
                    label=lbl or '专注番茄钟',
                    extra={'break_minutes': break_m},
                    persist=False,
                )
                return {
                    'ok': True,
                    'work_minutes': work_m,
                    'break_minutes': break_m,
                    'label': lbl or '专注番茄钟',
                }
            return {'ok': False, 'error': 'unknown alarm_pomodoro action'}

        if name == 'get_device_info':
            topic = str(args.get('topic') or 'time')
            if topic == 'time':
                now = datetime.datetime.now()
                return {
                    'ok': True,
                    'date': now.strftime('%Y-%m-%d'),
                    'time': now.strftime('%H:%M:%S'),
                    'weekday': ('周一', '周二', '周三', '周四', '周五', '周六', '周日')[now.weekday()],
                }
            if topic == 'battery':
                return {'ok': True, 'battery_pct': _read_battery()}
            if topic == 'music':
                st = MAPI.get_music_state(allow_demo=False)
                return {
                    'ok': True,
                    'status': 'playing' if music_info.get('was_playing') else st.get('status'),
                    'track': st.get('track'),
                    'artist': st.get('artist'),
                    'volume': st.get('volume'),
                }
            if topic == 'weather':
                return await self.loop.run_in_executor(None, _get_weather_summary)
            if topic == 'agents':
                return await self.loop.run_in_executor(None, _get_agents_summary)
            return {'ok': False, 'error': 'unknown topic'}

        if name == 'music_control':
            act = str(args.get('action') or 'status')
            if act == 'status':
                st = MAPI.get_music_state(allow_demo=False)
                return {
                    'ok': True,
                    'track': st.get('track'),
                    'artist': st.get('artist'),
                    'volume': st.get('volume'),
                    'status': 'playing' if music_info.get('was_playing') else st.get('status'),
                }
            if act in ('set_volume', 'vol_up', 'vol_down'):
                cur_v = music_info.get('volume')
                if cur_v is None:
                    cur_v = MAPI.get_music_state(allow_demo=False).get('volume', 70)
                if act == 'set_volume':
                    try:
                        nv = max(0, min(100, int(args.get('volume', cur_v))))
                    except Exception:
                        nv = cur_v
                elif act == 'vol_up':
                    nv = min(100, int(cur_v) + 15)
                else:
                    nv = max(0, int(cur_v) - 15)
                MAPI._mpv_cmd('set_property', 'volume', nv, timeout=0.20)
                music_info['volume'] = nv
                return {'ok': True, 'volume': nv}
            if act == 'pause':
                music_info['user_changed_music'] = True
                session_ctx['pending_post_action'] = ('pause',)
                return {'ok': True, 'status': 'paused'}
            if act == 'resume':
                music_info['user_changed_music'] = True
                session_ctx['pending_post_action'] = ('resume',)
                session_ctx['end_after_turn'] = True
                send_screen_cmd('switch_screen', target='music')
                return {'ok': True, 'status': 'will_resume_after_reply'}
            if act == 'toggle':
                music_info['user_changed_music'] = True
                if music_info.get('was_playing'):
                    session_ctx['pending_post_action'] = ('pause',)
                    return {'ok': True, 'status': 'paused'}
                session_ctx['pending_post_action'] = ('resume',)
                session_ctx['end_after_turn'] = True
                return {'ok': True, 'status': 'will_resume_after_reply'}
            if act in ('next', 'prev'):
                music_info['user_changed_music'] = True
                session_ctx['pending_post_action'] = (act,)
                session_ctx['end_after_turn'] = True
                send_screen_cmd('switch_screen', target='music')
                return {'ok': True, 'action': act, 'note': '简短确认后会自动切歌并开始播放'}
            return {'ok': False, 'error': 'unsupported action'}

        if name == 'music_play':
            query = str(args.get('query') or '').strip()
            if not query:
                return {'ok': False, 'error': '缺少歌曲名称'}
            song, err = await self.loop.run_in_executor(None, _ncm_search_playable, query)
            if not song:
                return {'ok': False, 'error': err or '未找到可播放歌曲'}
            music_info['user_changed_music'] = True
            session_ctx['pending_post_action'] = (
                'play_song', song['encryptedId'], song['originalId']
            )
            session_ctx['end_after_turn'] = True
            send_screen_cmd('switch_screen', target='music')
            return {
                'ok': True,
                'song': song['name'],
                'artist': song['artist'],
                'note': '已找到曲目，请简短告知用户即将播放，说完后会自动开始播放。',
            }

        if name == 'set_timer':
            secs = int(args.get('seconds') or 60)
            lbl = str(args.get('label') or '').strip()
            self._schedule_timer(secs, lbl)
            return {'ok': True, 'seconds': secs, 'label': lbl}

        if name == 'doubao_agent':
            prompt = str(args.get('prompt') or '').strip()
            if not prompt:
                return {'ok': False, 'error': '缺少任务指令 prompt'}
            async_mode = bool(args.get('async_mode', False))
            effort = str(args.get('effort') or 'low').strip().lower()
            new_sess = bool(args.get('new_session', False))
            write_voice_state(True, 'tool',
                              assistant_text='🤖 豆包 Agent 处理中：%s' % prompt[:48])
            return await self._dispatch_doubao(
                prompt, async_mode=async_mode, effort=effort, new_session=new_sess)

        if name == 'doubao_agent_status':
            tid = str(args.get('task_id') or '').strip()
            if tid and tid in self.doubao_tasks:
                t = self.doubao_tasks[tid]
                return {
                    'ok': True,
                    'task_id': t['id'],
                    'status': t['status'],
                    'prompt': t['prompt'][:80],
                    'content': t['result'][:1800],
                    'error': t['error'],
                }
            recent = sorted(self.doubao_tasks.values(),
                            key=lambda x: x['started_at'], reverse=True)[:5]
            return {
                'ok': True,
                'tasks': [{
                    'task_id': t['id'],
                    'status': t['status'],
                    'prompt': t['prompt'][:60],
                    'content': (t['result'][:800] if idx == 0 else t['result'][:200]),
                    'error': t['error'],
                } for idx, t in enumerate(recent)],
            }

        if name == 'memory_remember':
            mem = MEM.get_memory()
            return mem.add(
                content=str(args.get('content') or ''),
                entity=str(args.get('entity') or '用户'),
                category=str(args.get('category') or 'fact'),
                pinned=bool(args.get('pinned', False)),
                replace_id=args.get('replace_id'),
            )

        if name == 'memory_search':
            mem = MEM.get_memory()
            entity = str(args.get('entity') or '').strip()
            query = str(args.get('query') or '').strip()
            cat = str(args.get('category') or '').strip() or None
            lim = int(args.get('limit') or 6)
            if entity and not query:
                items = mem.related(entity, limit=lim)
            elif not query:
                items = mem.list_recent(limit=lim, category=cat)
            else:
                items = mem.search(query, limit=lim, category=cat)
            return {'ok': True, 'count': len(items), 'memories': items}

        if name == 'memory_forget':
            mem = MEM.get_memory()
            return mem.forget(fact_id=args.get('fact_id'), query=args.get('query'))

        if name == 'end_conversation':
            session_ctx['end_after_turn'] = True
            return {'ok': True}

        return {'ok': False, 'error': 'unknown tool: %s' % name}

    async def _run_session(self, stop_event, trigger='manual'):
        import websockets

        # Wait for wake-word listener to release hw:0,1 cleanly
        try:
            await asyncio.wait_for(self.wake_mic_released.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            pass

        if not self.model:
            self.model = await self.loop.run_in_executor(
                None, discover_live_model, self.api_key)
            log('auto-selected Live model: %s' % self.model)

        music_info = suspend_music_for_voice()
        await asyncio.sleep(0.18)

        player = AudioPlayer()
        rec_proc = None
        session_ctx = {
            'pending_post_action': None,
            'post_screen_cmd': None,
            'end_after_turn': False,
        }

        write_voice_state(True, 'connecting', assistant_text='正在连接 Gemini Live…')
        await player.write(CHIME_START)

        now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
        mem_profile = ''
        try:
            mem_profile = MEM.get_memory().profile_summary(max_chars=700)
        except Exception as e:
            log('memory profile load failed: %s' % e)
        mem_block = (
            '\n\n【已记住的用户核心信息（来自本地 Holographic 记忆库）】\n' + mem_profile
            if mem_profile else ''
        )
        sys_prompt = (
            '你是运行在桌面智能小屏（Redmi 5 Plus / vince）上的中文语音助手「小豆」。'
            '当前时间是 %s。'
            '回答请简洁、口语化、自然亲切，每次回复控制在 1 到 3 句话以内，不要念出 Markdown 符号。'
            '你具备联网搜索能力，遇到新闻、实时资讯、百科事实等问题可直接联网查询。'
            '所有网易云音乐播放、点歌、红心歌单、每日推荐、私人漫游、收藏、切歌、调音量，一律直接调用你自己的 music_* 工具。'
            '遇到切换屏幕、调亮度/关屏、查天气、查 AI 额度、设倒计时/定点闹钟/番茄钟时，直接调用相应本地工具。'
            '你拥有本地 Holographic 长期记忆（memory_remember / memory_search / memory_forget）：'
            '当用户明确说“记住……”或自然透露重要长期偏好、称呼、作息、习惯时主动调用 memory_remember；'
            '涉及过往约定、偏好或“我之前说过什么”时调用 memory_search 检索；'
            '遇到信息更新冲突时传 replace_id 替换旧记忆。'
            '遇到飞书任务/云文档/知识库/会议纪要/多维表格/笔记/云盘、生成 PPT/Word/PDF、豆包定时任务或需要多步执行的深度任务时，'
            '调用 doubao_agent 委派给设备上的豆包 Agent；简单查询用 async_mode=false，耗时任务用 async_mode=true。'
            '如果用户说再见或结束对话，调用 end_conversation 并简短道别。%s'
        ) % (now_str, mem_block)

        model_ref = self.model if self.model.startswith('models/') else ('models/' + self.model)
        setup_msg = {
            'setup': {
                'model': model_ref,
                'generationConfig': {
                    'responseModalities': ['AUDIO'],
                    'speechConfig': {
                        'voiceConfig': {
                            'prebuiltVoiceConfig': {
                                'voiceName': self.voice_name,
                            }
                        }
                    },
                },
                'inputAudioTranscription': {},
                'outputAudioTranscription': {},
                'systemInstruction': {
                    'parts': [{'text': sys_prompt}]
                },
                'tools': [
                    {'googleSearch': {}},
                    {'functionDeclarations': TOOL_DECLARATIONS},
                ],
            }
        }

        uri = '%s?key=%s' % (WS_ENDPOINT, self.api_key)
        state_holder = {
            'user_text': '',
            'assistant_text': '',
            'hud_state': 'listening',
            'last_activity': time.time(),
            'last_hud_write': 0.0,
        }

        def _flush_hud(force=False, tool=''):
            t = time.time()
            if not force and (t - state_holder['last_hud_write']) < 0.28:
                return
            state_holder['last_hud_write'] = t
            write_voice_state(
                True,
                state_holder['hud_state'],
                user_text=state_holder['user_text'],
                assistant_text=state_holder['assistant_text'],
                tool=tool,
            )

        try:
            async with websockets.connect(
                uri, max_size=8 * 1024 * 1024,
                ping_interval=20, ping_timeout=20, open_timeout=10,
            ) as ws:
                await ws.send(json.dumps(setup_msg))
                # Wait for setupComplete
                first_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                first_msg = json.loads(
                    first_raw.decode('utf-8') if isinstance(first_raw, bytes) else first_raw
                )
                if 'setupComplete' not in first_msg:
                    log('unexpected handshake: %s' % str(first_msg)[:200])
                log('Gemini Live connected (%s, voice=%s)' % (self.model, self.voice_name))
                state_holder['hud_state'] = 'listening'
                state_holder['assistant_text'] = ''
                state_holder['last_activity'] = time.time()
                _flush_hud(force=True)

                # Start 16 kHz mono PCM mic capture
                rec_proc = await asyncio.create_subprocess_exec(
                    'arecord', '-D', self.audio_in,
                    '-f', 'S16_LE', '-r', str(IN_RATE), '-c', '1',
                    '-t', 'raw', '--buffer-time=40000', '-q',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )

                silent_chunk_b64 = base64.b64encode(b'\x00' * CHUNK_BYTES).decode('ascii')

                async def mic_uplink():
                    while not stop_event.is_set():
                        chunk = await rec_proc.stdout.read(CHUNK_BYTES)
                        if not chunk:
                            break
                        if self.echo_guard and player.is_playing(tail_sec=0.45):
                            b64 = silent_chunk_b64
                        else:
                            if pcm_rms(chunk) > 0.018:
                                state_holder['last_activity'] = time.time()
                            b64 = base64.b64encode(chunk).decode('ascii')
                        msg = {
                            'realtimeInput': {
                                'audio': {
                                    'mimeType': 'audio/pcm;rate=16000',
                                    'data': b64,
                                }
                            }
                        }
                        try:
                            await ws.send(json.dumps(msg))
                        except Exception:
                            break

                async def idle_watchdog():
                    while not stop_event.is_set():
                        await asyncio.sleep(1.0)
                        if player.is_playing(tail_sec=0.8):
                            state_holder['last_activity'] = time.time()
                            continue
                        if (time.time() - state_holder['last_activity']) >= self.idle_timeout:
                            log('idle timeout (%ds) -> ending session' % int(self.idle_timeout))
                            stop_event.set()
                            break

                async def ws_downlink():
                    async for raw in ws:
                        if stop_event.is_set():
                            break
                        try:
                            msg = json.loads(
                                raw.decode('utf-8') if isinstance(raw, bytes) else raw
                            )
                        except Exception:
                            continue

                        sc = msg.get('serverContent')
                        if sc:
                            if sc.get('interrupted'):
                                log('barge-in interrupted')
                                await player.flush()
                                state_holder['hud_state'] = 'listening'
                                state_holder['assistant_text'] = ''
                                _flush_hud(force=True)

                            in_tr = sc.get('inputTranscription')
                            if isinstance(in_tr, dict) and in_tr.get('text'):
                                state_holder['last_activity'] = time.time()
                                if state_holder['hud_state'] == 'speaking':
                                    state_holder['user_text'] = ''
                                state_holder['hud_state'] = 'listening'
                                state_holder['user_text'] += in_tr['text']
                                _flush_hud()

                            out_tr = sc.get('outputTranscription')
                            if isinstance(out_tr, dict) and out_tr.get('text'):
                                state_holder['last_activity'] = time.time()
                                state_holder['hud_state'] = 'speaking'
                                state_holder['assistant_text'] += out_tr['text']
                                _flush_hud()

                            mt = sc.get('modelTurn')
                            if isinstance(mt, dict):
                                for part in (mt.get('parts') or []):
                                    inline = part.get('inlineData')
                                    if inline and inline.get('data'):
                                        state_holder['last_activity'] = time.time()
                                        if state_holder['hud_state'] != 'speaking':
                                            state_holder['hud_state'] = 'speaking'
                                            _flush_hud(force=True)
                                        pcm = base64.b64decode(inline['data'])
                                        await player.write(pcm)
                                    elif part.get('text') and not part.get('thought'):
                                        state_holder['assistant_text'] += part['text']
                                        _flush_hud()

                            if sc.get('turnComplete'):
                                state_holder['last_activity'] = time.time()
                                _flush_hud(force=True)
                                if session_ctx.get('end_after_turn'):
                                    log('turn complete + end_after_turn -> closing session')
                                    stop_event.set()
                                    break
                                # Ready for next turn
                                state_holder['hud_state'] = 'listening'
                                state_holder['user_text'] = ''
                                state_holder['assistant_text'] = ''
                                # Keep final transcript visible briefly while audio drains
                                rem = max(0.0, player.playback_end_ts - time.time())
                                if rem > 0.1:
                                    self.loop.call_later(
                                        min(4.0, rem + 0.35),
                                        lambda: (not stop_event.is_set()) and _flush_hud(force=True),
                                    )
                                else:
                                    _flush_hud(force=True)

                        tc = msg.get('toolCall')
                        if tc and tc.get('functionCalls'):
                            state_holder['last_activity'] = time.time()
                            responses = []
                            for call in tc['functionCalls']:
                                cid = call.get('id')
                                cname = call.get('name')
                                cargs = call.get('args') or {}
                                state_holder['hud_state'] = 'tool'
                                _flush_hud(force=True, tool=cname)
                                try:
                                    res = await self._exec_tool(
                                        cname, cargs, music_info, session_ctx)
                                except Exception as te:
                                    res = {'ok': False, 'error': str(te)}
                                responses.append({
                                    'id': cid,
                                    'name': cname,
                                    'response': res,
                                })
                            await ws.send(json.dumps({
                                'toolResponse': {'functionResponses': responses}
                            }))

                t_up = asyncio.create_task(mic_uplink())
                t_dn = asyncio.create_task(ws_downlink())
                t_wd = asyncio.create_task(idle_watchdog())
                t_st = asyncio.create_task(stop_event.wait())

                _, pending = await asyncio.wait(
                    [t_up, t_dn, t_wd, t_st],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                stop_event.set()
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

        except Exception as e:
            log('Gemini Live session error: %s' % e)
            write_voice_state(True, 'error', error='连接失败: %s' % str(e)[:60])
            await player.write(CHIME_ERROR)
            await player.drain_and_close(max_wait=2.0)
            await asyncio.sleep(2.2)
        finally:
            if rec_proc is not None and rec_proc.returncode is None:
                try:
                    rec_proc.terminate()
                    await asyncio.wait_for(rec_proc.wait(), timeout=1.0)
                except Exception:
                    try:
                        rec_proc.kill()
                    except Exception:
                        pass

            # Let final spoken confirmation drain smoothly, then play soft end chime
            if not session_ctx.get('pending_post_action'):
                await player.write(CHIME_END)
            await player.drain_and_close(max_wait=6.0)
            await asyncio.sleep(0.15)

            restore_music_after_voice(music_info, session_ctx.get('pending_post_action'))
            write_voice_state(False, 'idle')
            if session_ctx.get('post_screen_cmd'):
                await asyncio.sleep(0.25)
                act_name, act_kwargs = session_ctx['post_screen_cmd']
                send_screen_cmd(act_name, **act_kwargs)
            self.session_active.clear()
            log('session ended cleanly')

    async def run(self):
        self.reload_config()
        write_voice_state(False, 'idle')
        self._load_saved_alarms()

        key_devs = find_volume_key_devs()
        fds = []
        for path, name in key_devs:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                self.loop.add_reader(fd, self._on_key_readable, fd, name)
                fds.append(fd)
                log('watching volume button: %s (%s)' % (path, name))
            except Exception as e:
                log('open %s failed: %s' % (path, e))

        if not fds:
            log('WARNING: no hardware volume keys found (can still trigger via SIGUSR1)')

        # Initialize optional local Chinese wake word engine (sherpa-onnx)
        wake_task = None
        stop_all = asyncio.Event()
        if self.wake_enabled and self.wake_words:
            self.kws, self.kws_phrases = build_kws_spotter(
                self.kws_model_dir, self.wake_words,
                score=self.wake_score, threshold=self.wake_threshold,
            )
            if self.kws is not None:
                log('wake word active: %s (score=%.2f threshold=%.2f)'
                    % (', '.join(self.kws_phrases), self.wake_score, self.wake_threshold))
                wake_task = self.loop.create_task(self._wake_loop(stop_all))

        if self.api_key:
            log('ready (key configured, model=%s, voice=%s, echo_guard=%s, wake=%s)'
                % (self.model or 'auto', self.voice_name, self.echo_guard,
                   bool(self.kws is not None)))
        else:
            log('ready (waiting for API key — run: phoen-voice-setup)')

        # Allow SIGUSR1 to toggle a voice session (handy for testing via SSH)
        self.loop.add_signal_handler(signal.SIGUSR1, self.toggle_session)

        for sig in (signal.SIGTERM, signal.SIGINT):
            self.loop.add_signal_handler(sig, stop_all.set)

        try:
            await stop_all.wait()
        finally:
            if self.session_stop is not None:
                self.session_stop.set()
            if self.session_task is not None and not self.session_task.done():
                try:
                    await asyncio.wait_for(self.session_task, timeout=3.0)
                except Exception:
                    self.session_task.cancel()
            if wake_task is not None and not wake_task.done():
                try:
                    await asyncio.wait_for(wake_task, timeout=2.0)
                except Exception:
                    wake_task.cancel()
            for fd in fds:
                try:
                    self.loop.remove_reader(fd)
                    os.close(fd)
                except Exception:
                    pass
            write_voice_state(False, 'idle')


def main():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    daemon = VoiceDaemon(loop)
    try:
        loop.run_until_complete(daemon.run())
    finally:
        loop.close()


if __name__ == '__main__':
    main()
