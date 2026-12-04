"""
画像アップロードからSNS投稿文＆ハッシュタグを自動生成するStreamlitアプリ（OpenRouter API / Streamlit Cloud対応版）

【事前準備】
1. 必要なライブラリをインストールしてください:
   pip install streamlit openai pillow
2. APIキーを以下のいずれかに設定してください（画面にAPIキー入力欄は出しません）:
   - Streamlit Cloud: 管理画面の「Settings」→「Secrets」に OPENROUTER_API_KEY = "あなたのAPIキー" を登録
   - ローカル実行: .streamlit/secrets.toml または環境変数 OPENROUTER_API_KEY に設定

【実行方法】
streamlit run sns_post_generator.py
"""

import base64
import io
import os
import re
import time
from PIL import Image
import streamlit as st
from openai import OpenAI

# ==========================================
# 1. ページの基本設定
# ==========================================
st.set_page_config(
    page_title="SNS投稿文＆ハッシュタグ自動生成",
    page_icon="📸",
    layout="wide"
)

st.title("📸 SNS投稿文＆ハッシュタグ自動生成")
st.caption("写真をアップロードするだけで、プラットフォームに合わせた投稿文とハッシュタグをAIが提案します。")

# ==========================================
# 2. 画像の高速化（リサイズ＆JPEG圧縮）関数
# ==========================================
def optimize_image_for_ai(img: Image.Image, max_size: int = 768) -> bytes:
    """AIの処理速度を上げるため、画像を小さくリサイズして軽量なJPEGに変換します。"""
    img_copy = img.copy()
    # 透過画像（PNGなど）をJPEG保存できるようRGBに変換
    if img_copy.mode in ("RGBA", "P"):
        img_copy = img_copy.convert("RGB")
    # アスペクト比を保ったまま長辺を max_size 以下に縮小
    img_copy.thumbnail((max_size, max_size))
    img_buffer = io.BytesIO()
    img_copy.save(img_buffer, format="JPEG", quality=80)
    return img_buffer.getvalue()


def highlight_hashtags(text: str) -> str:
    """Markdownの見出し（# 見出し）を除き、ハッシュタグ（#タグ）だけを青文字にします。"""
    return re.sub(
        r"(?<![\w#])(#[^\s#、。,.!?！？「」『』()（）\[\]【】\*]+)",
        r'<span style="color: #1d9bf0; font-weight: 500;">\1</span>',
        text
    )


def get_api_key() -> str:
    """Streamlit Secrets または環境変数からOpenRouter APIキーを取得します。"""
    try:
        if "OPENROUTER_API_KEY" in st.secrets:
            return st.secrets["OPENROUTER_API_KEY"]
    except Exception:
        pass
    return os.environ.get("OPENROUTER_API_KEY", "")


# ==========================================
# 3. サイドバー（詳細オプション）
# ==========================================
# OpenRouterの無料・画像対応モデル（混雑時は自動で次のモデルへフォールバック）
FREE_VISION_MODELS = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "openrouter/free",
]

with st.sidebar:
    st.header("🎛️ 生成オプション")

    # 提案パターン数（少ないほど高速に生成されます）
    num_patterns = st.slider(
        "提案パターン数（少ないほど高速）",
        min_value=1,
        max_value=3,
        value=1,
        help="1パターンにすると最も速く結果が出ます。"
    )

    # ハッシュタグの個数
    num_hashtags = st.slider(
        "ハッシュタグの数",
        min_value=3,
        max_value=15,
        value=7
    )

    # 絵文字の量
    emoji_level = st.select_slider(
        "絵文字の量",
        options=["なし", "控えめ", "ちょうどよく", "多め"],
        value="ちょうどよく"
    )

# ==========================================
# 4. セッション状態の初期化
# ==========================================
if "generated_result" not in st.session_state:
    st.session_state.generated_result = None
if "last_platform" not in st.session_state:
    st.session_state.last_platform = ""

# ==========================================
# 5. メインエリア（左：画像アップロード / 右：条件指定）
# ==========================================
col_left, col_right = st.columns([1, 1], gap="large")

with col_left:
    st.subheader("1️⃣ 写真をアップロード")
    uploaded_file = st.file_uploader(
        "投稿したい画像を選択してください（JPG / PNG / WebP）",
        type=["jpg", "jpeg", "png", "webp"]
    )

    image = None
    if uploaded_file is not None:
        try:
            image = Image.open(uploaded_file)
            st.image(image, caption="アップロードされた画像", use_container_width=True)
        except Exception as e:
            st.error(f"画像の読み込みに失敗しました: {e}")
    else:
        st.info("👆 カフェのスイーツ、旅行先の風景、日常の一コマなどの写真をアップしてみてください。")

with col_right:
    st.subheader("2️⃣ 投稿のスタイルを選択")

    # プラットフォーム選択
    platform = st.radio(
        "投稿先プラットフォーム",
        options=["Instagram", "X (旧Twitter)", "TikTok", "Threads"],
        horizontal=True
    )

    # トーン・雰囲気の選択
    tone = st.selectbox(
        "文章のトーン・雰囲気",
        options=[
            "おしゃれ・エモい",
            "親しみやすい・カジュアル",
            "面白・ユーモア系",
            "丁寧・上品",
            "シンプル・短め（写真映え重視）"
        ]
    )

    # 補足メモ（任意）
    extra_memo = st.text_area(
        "補足情報（任意）",
        placeholder="例：渋谷の隠れ家カフェ。季節限定の苺パフェが絶品だった！友達と週末に訪問。",
        height=100,
        help="店名・場所・感想・伝えたいことなどを入れておくと、より自然な投稿文になります。"
    )

    st.write("")  # 余白調整

    # 生成ボタン
    generate_btn = st.button(
        "✨ 投稿文＆ハッシュタグを生成する",
        type="primary",
        use_container_width=True
    )

# ==========================================
# 6. AIによる生成処理
# ==========================================
if generate_btn:
    # バリデーションチェック
    if image is None:
        st.warning("⚠️ まずは画像をアップロードしてください。")
        st.stop()

    api_key = get_api_key()
    if not api_key:
        st.error(
            "⚠️ APIキーが設定されていません。Streamlit Cloudの「Settings」→「Secrets」に "
            "`OPENROUTER_API_KEY` を設定してください。"
        )
        st.stop()

    # プラットフォームごとの文字数や特徴のガイドライン
    platform_guidelines = {
        "Instagram": "視覚的な魅力を引き立て、改行や余白を活かして読みやすくする。保存やコメントを促す一言があると良い。",
        "X (旧Twitter)": "ハッシュタグを含めて全角140文字以内に収まるよう、簡潔でキャッチー・共感を呼ぶ表現にする。",
        "TikTok": "短くテンポの良いキャッチコピー風にし、トレンド感のあるハッシュタグを混ぜる。",
        "Threads": "フォロワーに語りかけるような、自然体で会話が生まれやすいトーンにする。"
    }

    prompt = f"""
あなたはプロのSNSマーケター兼コピーライターです。
添付された画像を分析し、以下の条件に合うSNS投稿文とハッシュタグを {num_patterns} パターン提案してください。

【条件】
- 投稿先プラットフォーム: {platform}
  （ポイント: {platform_guidelines[platform]}）
- 文章のトーン: {tone}
- 絵文字の量: {emoji_level}
- ハッシュタグの数: 各パターンにつき {num_hashtags} 個程度
- ハッシュタグの言語: **すべて日本語のみ**にする（英語・アルファベット表記は使わない。例: #カフェ巡り #今日のおやつ #写真好きな人と繋がりたい）
- ユーザーからの補足情報: {extra_memo if extra_memo.strip() else "特になし"}

【出力フォーマット】
見やすいMarkdown形式で、各パターンごとに以下を出力してください。
- パターン名（例：### パターン1：〇〇風）
- 投稿文（キャプション）
- ハッシュタグ（見出しは必ず「ハッシュタグ」のみにし、「日本語のハッシュタグ」と書かないこと。タグ自体はすべて日本語の #タグ で半角スペース区切りにする）

※前置きや挨拶は不要です。すぐにパターン1から出力してください。
"""

    st.divider()
    st.subheader(f"✨ {platform} 向けの提案結果")

    status_box = st.empty()
    output_box = st.empty()

    status_box.info("⏳ 画像を解析中...（数秒お待ちください）")
    start_time = time.time()

    try:
        # 画像を軽量化してBase64文字列に変換（送信を高速化）
        img_bytes = optimize_image_for_ai(image, max_size=768)
        base64_image = base64.b64encode(img_bytes).decode("utf-8")

        # OpenRouter（OpenAI互換）クライアントの初期化
        client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key,
        )

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{base64_image}",
                        },
                    },
                ],
            }
        ]

        # 無料モデルの混雑（429等）に備えて順番に試行
        stream = None
        last_error = None
        for model_name in FREE_VISION_MODELS:
            try:
                stream = client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=0.7,
                    stream=True,
                )
                break
            except Exception as model_err:
                last_error = model_err
                continue

        if stream is None:
            raise last_error

        full_text = ""
        first_token_received = False

        for chunk in stream:
            choices = getattr(chunk, "choices", None)
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            content = getattr(delta, "content", "") or ""

            if content:
                if not first_token_received:
                    first_token_received = True
                    status_box.info("✍️ 投稿文を生成中...")
                full_text += content
                # カーソル記号を付けてリアルタイムに画面を更新（ハッシュタグを青文字表示）
                output_box.markdown(highlight_hashtags(full_text) + "▌", unsafe_allow_html=True)

        elapsed = time.time() - start_time

        if full_text.strip():
            # 生成完了後、カーソルを消して最終結果を表示
            status_box.success(f"✅ 生成完了！（処理時間: {elapsed:.1f}秒）")
            output_box.markdown(highlight_hashtags(full_text), unsafe_allow_html=True)
            st.session_state.generated_result = full_text
            st.session_state.last_platform = platform
        else:
            status_box.warning("⚠️ AIからテキストが出力されませんでした。別の画像で試してみてください。")

    except Exception as e:
        status_box.empty()
        st.error(f"生成中にエラーが発生しました: {e}")

# ==========================================
# 7. 生成結果のコピーエリア（生成直後・再描画時）
# ==========================================
if st.session_state.generated_result is not None:
    if not generate_btn:
        st.divider()
        st.subheader("✨ 前回の生成結果")
        st.markdown(highlight_hashtags(st.session_state.generated_result), unsafe_allow_html=True)

    st.markdown("#### 📋 コピー用（右上のアイコンで全文コピーできます）")
    st.code(st.session_state.generated_result, language=None)
