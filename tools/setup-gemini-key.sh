#!/usr/bin/env bash
# Interactive Gemini Live API Key setup for phone-screen on vince.
# Safely stores key in /etc/phone-screen/gemini.env (chmod 600),
# verifies connectivity, auto-detects Live native-audio models,
# and restarts phone-voice.service.

set -euo pipefail

ENV_FILE="/etc/phone-screen/gemini.env"
ENV_DIR="$(dirname "$ENV_FILE")"

echo "=========================================="
echo "  phone-screen · Gemini Live 语音配置向导"
echo "=========================================="
echo ""

if [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行（例如: sudo phone-voice-setup）" >&2
  exit 1
fi

EXISTING_KEY=""
EXISTING_WAKE="小豆小豆"
if [ -f "$ENV_FILE" ]; then
  EXISTING_KEY="$(grep -E '^GEMINI_API_KEY=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  OLD_W="$(grep -E '^GEMINI_WAKE_WORDS=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  [ -n "$OLD_W" ] && EXISTING_WAKE="$OLD_W"
fi

if [ -n "$EXISTING_KEY" ]; then
  read -rsp "1) Gemini API Key（直接回车保留已配置的 Key，或粘贴新 Key）: " API_KEY
  echo ""
  API_KEY="$(printf '%s' "$API_KEY" | tr -d '[:space:]')"
  [ -z "$API_KEY" ] && API_KEY="$EXISTING_KEY"
else
  read -rsp "1) 请粘贴你的 Gemini API Key（输入时隐藏不回显）: " API_KEY
  echo ""
  API_KEY="$(printf '%s' "$API_KEY" | tr -d '[:space:]')"
fi

if [ -z "$API_KEY" ]; then
  echo "错误：API Key 不能为空。" >&2
  exit 1
fi

echo ""
echo "2) 正在验证 API Key 并自动检测可用的 Gemini Live 模型..."

DETECT_OUT="$(GEMINI_TEST_KEY="$API_KEY" python3 - <<'PY'
import json, os, sys, urllib.error, urllib.request

key = os.environ["GEMINI_TEST_KEY"]
url = "https://generativelanguage.googleapis.com/v1beta/models?key=" + key
try:
    req = urllib.request.Request(url, headers={"User-Agent": "phone-voice-setup/1.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
except urllib.error.HTTPError as e:
    body = e.read().decode("utf-8", "replace")
    print("ERR:HTTP %d: %s" % (e.code, body[:240]))
    sys.exit(2)
except Exception as e:
    print("ERR:%s" % e)
    sys.exit(2)

live = []
for m in data.get("models") or []:
    if "bidiGenerateContent" in (m.get("supportedGenerationMethods") or []):
        name = str(m.get("name") or "").replace("models/", "")
        if name:
            live.append(name)

native = sorted([n for n in live if "native-audio" in n], reverse=True)
others = sorted([n for n in live if "native-audio" not in n], reverse=True)
ordered = native + others
print("OK:" + ",".join(ordered))
PY
)" || true

if [[ "$DETECT_OUT" == ERR:* ]]; then
  echo "验证失败：${DETECT_OUT#ERR:}" >&2
  echo "请检查 API Key 是否正确，或网络是否可访问 generativelanguage.googleapis.com。" >&2
  exit 1
fi

MODELS_CSV="${DETECT_OUT#OK:}"
DEFAULT_MODEL="gemini-2.5-flash-native-audio-preview-12-2025"

if [ -n "$MODELS_CSV" ]; then
  IFS=',' read -r -a LIVE_MODELS <<< "$MODELS_CSV"
  DEFAULT_MODEL="${LIVE_MODELS[0]}"
  echo "   ✓ Key 验证通过！检测到以下 Gemini Live 模型："
  for i in "${!LIVE_MODELS[@]}"; do
    mark=""
    [ "$i" -eq 0 ] && mark=" (默认推荐)"
    echo "     [$((i+1))] ${LIVE_MODELS[$i]}${mark}"
  done
  echo ""
  read -rp "3) 选择模型编号或直接输入模型名 [直接回车用默认 $DEFAULT_MODEL]: " MODEL_IN
  MODEL_IN="$(printf '%s' "$MODEL_IN" | tr -d '[:space:]')"
  if [ -z "$MODEL_IN" ]; then
    CHOSEN_MODEL="$DEFAULT_MODEL"
  elif [[ "$MODEL_IN" =~ ^[0-9]+$ ]] && [ "$MODEL_IN" -ge 1 ] && [ "$MODEL_IN" -le "${#LIVE_MODELS[@]}" ]; then
    CHOSEN_MODEL="${LIVE_MODELS[$((MODEL_IN-1))]}"
  else
    CHOSEN_MODEL="$MODEL_IN"
  fi
else
  echo "   ✓ Key 有效，但未列出 bidiGenerateContent 模型，将使用默认：$DEFAULT_MODEL"
  read -rp "3) 模型名称 [回车默认 $DEFAULT_MODEL]: " MODEL_IN
  CHOSEN_MODEL="${MODEL_IN:-$DEFAULT_MODEL}"
fi

echo ""
echo "4) 选择语音音色："
echo "   [1] Aoede  - 自然清亮女声 (默认)"
echo "   [2] Puck   - 轻松活泼男声"
echo "   [3] Kore   - 温和知性女声"
echo "   [4] Charon - 沉稳磁性男声"
echo "   [5] Zephyr - 明快自然女声"
read -rp "   输入编号 [1-5，回车默认 1]: " VOICE_IN
case "${VOICE_IN:-1}" in
  2|Puck|puck)     CHOSEN_VOICE="Puck" ;;
  3|Kore|kore)     CHOSEN_VOICE="Kore" ;;
  4|Charon|charon) CHOSEN_VOICE="Charon" ;;
  5|Zephyr|zephyr) CHOSEN_VOICE="Zephyr" ;;
  *)               CHOSEN_VOICE="Aoede" ;;
esac

echo ""
echo "5) 配置本地中文语音唤醒词（逗号分隔，例如 你好小屏,小屏小屏；输入 off 关闭唤醒词）："
read -rp "   唤醒词 [回车默认 $EXISTING_WAKE]: " WAKE_IN
WAKE_IN="$(printf '%s' "$WAKE_IN" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
if [ -z "$WAKE_IN" ]; then
  CHOSEN_WAKE="$EXISTING_WAKE"
  WAKE_ENABLED="1"
elif [ "$WAKE_IN" = "off" ] || [ "$WAKE_IN" = "0" ]; then
  CHOSEN_WAKE=""
  WAKE_ENABLED="0"
else
  CHOSEN_WAKE="$WAKE_IN"
  WAKE_ENABLED="1"
fi

mkdir -p "$ENV_DIR"
umask 077
cat > "$ENV_FILE" <<EOF
# phone-screen Gemini Live configuration (root-only, chmod 600)
GEMINI_API_KEY=${API_KEY}
GEMINI_MODEL=${CHOSEN_MODEL}
GEMINI_VOICE=${CHOSEN_VOICE}
GEMINI_IDLE_TIMEOUT=25
GEMINI_ECHO_GUARD=1
GEMINI_AUDIO_IN=hw:0,1
GEMINI_AUDIO_OUT=default
GEMINI_WAKE_ENABLED=${WAKE_ENABLED}
GEMINI_WAKE_WORDS=${CHOSEN_WAKE}
GEMINI_WAKE_SCORE=2.0
GEMINI_WAKE_THRESHOLD=0.20
EOF
chmod 600 "$ENV_FILE"

echo ""
echo "6) 已安全写入 $ENV_FILE (权限 600)，正在启动 phone-voice 服务..."
systemctl daemon-reload
systemctl enable phone-voice >/dev/null 2>&1 || true
systemctl restart phone-voice
sleep 1

STATUS="$(systemctl is-active phone-voice || true)"
echo "   服务状态: $STATUS"
echo "   模型:     $CHOSEN_MODEL"
echo "   音色:     $CHOSEN_VOICE"
echo "   唤醒词:   ${CHOSEN_WAKE:-已关闭}"
echo ""
if [ "$STATUS" = "active" ]; then
  echo "🎉 配置完成！现在可直接喊唤醒词（${CHOSEN_WAKE:-已关闭}）或按 vince 侧面【音量键】对话。"
  echo "   再次按音量键、说「再见」或静音 25 秒自动结束对话。"
  echo "   查看实时日志: journalctl -u phone-voice -f"
else
  echo "⚠️ 服务未正常启动，请运行: journalctl -u phone-voice -n 30 --no-pager"
  exit 1
fi
