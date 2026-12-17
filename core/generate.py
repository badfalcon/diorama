#!/usr/bin/env python3
"""
generate.py
------------------------------------------------------------
room_depth.py で作った「部屋の足場画像」＋プロンプトを、
Stability AI の Control:Structure に送り、角度を守った別の部屋を生成する。

窓口は Comfy(stability.comfy.org)。Stability の画像 API は 2026-12-10 に Comfy へ
移った(パスとパラメータは同じ。キーは Comfy のもので、Stability のキーは通らない)。

ポイント:
- ControlNetを自分のPCで動かさない(GPU不要)。ネットの窓口に1回POSTするだけ。
- これで「APIが呼べない/完成しない」前回の壁を回避する。

準備(初回だけ):
  1) APIキーを取得: https://platform.comfy.org/profile/api-keys (キーは一度しか表示されない)
     クレジットを追加: https://platform.comfy.org/settings/billing (最低 $5)
  2) ライブラリ: pip install requests
  3) 環境変数にキーを設定:
       mac/Linux :  export COMFY_API_KEY="comfyui-..."
       Windows   :  $env:COMFY_API_KEY="comfyui-..."   (PowerShell)

実行:
  python core/generate.py --guide room.png \
        --prompt "cozy scandinavian living room, wide angle, photographic"

  # 角度の効き具合を調整(0.0〜1.0)。守られない→上げる / 線が残る・固い→下げる
  python core/generate.py --guide room.png --prompt "..." --strength 0.6

補足:
  この API 呼び出しは phase0.py からも再利用する(単一ソース)。
  生成の中身は generate_structure() に切り出してある。
"""
import os, sys, json, time, argparse
import requests

# ターゲットは Windows。既定コンソール(cp932)は ✓ / → 等を出せず
# UnicodeEncodeError で落ちるため、標準出力を UTF-8 に統一しておく。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

API_URL = "https://stability.comfy.org/v2beta/stable-image/control/structure"
KEY_ENV = "COMFY_API_KEY"   # APIキーは環境変数のみ(コード/ログ/metaに残さない)
KEY_HELP = (f"環境変数 {KEY_ENV} が未設定です。Stability の画像 API は Comfy へ移りました"
            "(Stability のキーは使えません)。\n"
            "  キー発行: https://platform.comfy.org/profile/api-keys\n"
            f'  PowerShell: $env:{KEY_ENV}="comfyui-..."')

DEFAULT_NEG = ("people, person, text, watermark, lowres, distorted, "
               "grid, wireframe, blueprint, schematic")


class StabilityError(Exception):
    """Stability API 呼び出しの失敗。retryable=True は一時的(待って再試行する価値あり)。"""
    def __init__(self, message, *, retryable=False, status=None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


def generate_structure(guide_path, prompt, *, negative=DEFAULT_NEG,
                       strength=0.7, seed=0, key=None, timeout=120):
    """足場画像＋プロンプトを Control:Structure に投げ、生成PNGのバイト列と
    付随情報(finish_reason / result_seed)を返す。

    - 送信するのは合成足場画像＋テキストのみ(モードA。元写真のピクセルは送らない)。
    - 失敗は StabilityError で通知。一時的な失敗(429/5xx/timeout)は retryable=True。
    戻り値: (content_bytes, info_dict)
    """
    key = key or os.environ.get(KEY_ENV)
    if not key:
        raise StabilityError(KEY_HELP, retryable=False)
    if not os.path.exists(guide_path):
        raise StabilityError(f"足場画像が見つかりません: {guide_path}", retryable=False)

    try:
        with open(guide_path, "rb") as f:
            resp = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {key}", "Accept": "image/*"},
                files={"image": f},
                data={
                    "prompt": prompt,
                    "negative_prompt": negative,
                    "control_strength": strength,
                    "seed": seed,
                    "output_format": "png",
                },
                timeout=timeout,
            )
    except requests.exceptions.RequestException as e:
        # ネットワーク/タイムアウトは一時的とみなす
        raise StabilityError(f"通信エラー(プロキシ/ネットワーク?): {e}", retryable=True)

    if resp.status_code == 200:
        info = {"finish_reason": resp.headers.get("finish-reason"),
                "result_seed": resp.headers.get("seed")}
        return resp.content, info
    elif resp.status_code in (401, 403):
        raise StabilityError("認証エラー: APIキーが間違っている/失効しています"
                             "(Comfy のキーが必要。Stability のキーは通りません)。",
                             retryable=False, status=resp.status_code)
    elif resp.status_code == 402:
        raise StabilityError("クレジット不足: Comfy の残高を確認してください"
                             "(https://platform.comfy.org/settings/billing)。",
                             retryable=False, status=resp.status_code)
    elif resp.status_code == 410:
        raise StabilityError(f"この窓口は廃止されました(410): {_msg(resp)}\n"
                             "  generate.py の API_URL を移行先に直す必要があります。",
                             retryable=False, status=410)
    elif resp.status_code == 429:
        raise StabilityError("レート制限(429)。", retryable=True, status=429)
    elif resp.status_code in (400, 413, 422):
        raise StabilityError(f"リクエスト不正: {_msg(resp)}",
                             retryable=False, status=resp.status_code)
    else:
        raise StabilityError(f"サーバエラー {resp.status_code}: {_msg(resp)}",
                             retryable=True, status=resp.status_code)


def generate_with_retry(guide, prompt, *, negative=DEFAULT_NEG, strength=0.7,
                        seed=0, max_retries=2):
    """1枚分を上限付きで生成する。戻り値: (content|None, meta_dict)。
    meta には status(ok/filtered/failed)・実際に使ったseed・finish_reason・エラーを含む。"""
    attempt = 0
    cur_seed = seed
    last_err = None
    while attempt <= max_retries:
        attempt += 1
        try:
            content, info = generate_structure(
                guide, prompt, negative=negative,
                strength=strength, seed=cur_seed)
        except StabilityError as e:
            last_err = str(e)
            if e.retryable and attempt <= max_retries:
                back = min(2 ** attempt, 20)  # 2,4,8,16,20s(上限付き)
                print(f"    ⟳ 一時的失敗({e})… {back}s 待って再試行 "
                      f"[{attempt}/{max_retries}]")
                time.sleep(back)
                continue
            # 恒久的失敗 or リトライ上限
            return None, {"status": "failed", "seed": cur_seed, "error": last_err}

        fr = (info.get("finish_reason") or "").upper()
        if fr and fr != "SUCCESS":
            # 安全フィルタ等。seedを変えて上限まで再挑戦。
            last_err = f"finish_reason={fr}"
            if attempt <= max_retries:
                cur_seed += 10000
                print(f"    ⟳ finish_reason={fr}… seedを変えて再試行 "
                      f"[{attempt}/{max_retries}]")
                continue
            return content, {"status": "filtered", "seed": cur_seed,
                             "finish_reason": fr, "result_seed": info.get("result_seed")}

        return content, {"status": "ok", "seed": cur_seed,
                         "finish_reason": info.get("finish_reason") or "SUCCESS",
                         "result_seed": info.get("result_seed")}

    return None, {"status": "failed", "seed": cur_seed, "error": last_err}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--guide", required=True, help="足場画像(room_depth.pyの出力)")
    ap.add_argument("--prompt", required=True, help="描いてほしいシーン(英語が無難)")
    ap.add_argument("--negative", default=DEFAULT_NEG)
    ap.add_argument("--strength", type=float, default=0.7,
                    help="角度の効き(0.0〜1.0)。守られない→上げ / 固い・線残り→下げ")
    ap.add_argument("--seed", type=int, default=0, help="0=ランダム")
    ap.add_argument("--out", default="result.png")
    a = ap.parse_args()

    try:
        content, info = generate_structure(
            a.guide, a.prompt, negative=a.negative,
            strength=a.strength, seed=a.seed)
    except StabilityError as e:
        sys.exit(f"✗ {e}")

    with open(a.out, "wb") as out:
        out.write(content)
    # 付随メタ情報も保存(再現用)
    meta = {"guide": a.guide, "prompt": a.prompt, "negative": a.negative,
            "strength": a.strength, "seed": a.seed,
            "finish_reason": info.get("finish_reason"),
            "result_seed": info.get("result_seed")}
    with open(a.out + ".meta.json", "w", encoding="utf-8") as mf:
        json.dump(meta, mf, ensure_ascii=False, indent=2)
    fr = info.get("finish_reason") or ""
    if fr and fr.upper() != "SUCCESS":
        print(f"△ 生成はされたが finish-reason={fr}（安全フィルタ等の可能性）")
    print(f"✓ 保存: {a.out}")
    print("  → この画像のパースが room.png の角度と合っているか見比べてください。")


def _msg(resp):
    try:
        return json.dumps(resp.json(), ensure_ascii=False)
    except Exception:
        return resp.text[:300]


if __name__ == "__main__":
    main()
