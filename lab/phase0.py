#!/usr/bin/env python3
"""
phase0.py
------------------------------------------------------------
Phase 0（スパイク）の検証ドライバ。仕様書 §19 の成功ゲートを回すための道具。

やること:
  1) 1つの足場(depth)＋1つのプロンプトで、seedを変えてN枚(既定10)生成する。
  2) 各生成に「上限付きリトライ」を掛ける(無限ループ禁止・制約5)。
       - 一時的失敗(429/5xx/timeout)  → 同じseedで待って再試行
       - 安全フィルタ等で finish-reason≠SUCCESS → seedを変えて再試行
  3) 足場＋全結果を1枚に並べたコンタクトシートPNGを出力し、目視判定を楽にする。

成功ゲート(§19): 同一足場＋プロンプトの10枚中、目視で「パースが参照に概ね一致」
と言えるものが ≥6/10、かつ足場の線/格子が最終画像に残っていないこと。

プライバシー(モードA): 送信するのは合成足場画像＋テキストのみ。元写真は送らない。
APIキー: 環境変数 COMFY_API_KEY のみ(コード/ログ/metaに残さない)。

使い方:
  python lab/phase0.py --guide lab/room_1point.png \
      --prompt "cozy scandinavian living room, wide angle interior, photographic"

  python lab/phase0.py --guide lab/room_2point.png --prompt "..." --n 10 --strength 0.7
"""
import os, sys, json, time, argparse, math

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import generate  # 生成API呼び出しは generate.py に集約(単一ソース)
from PIL import Image, ImageDraw

# ターゲットは Windows。既定コンソール(cp932)は ✓ / → 等を出せず
# UnicodeEncodeError で落ちるため、標準出力を UTF-8 に統一しておく(表示不能な
# 文字は置換して、少なくともクラッシュさせない)。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _label(draw, xy, text, box_w):
    """帯にラベルを描く(左上基準)。"""
    draw.rectangle([xy[0], xy[1], xy[0] + box_w, xy[1] + 20], fill=(20, 20, 24))
    draw.text((xy[0] + 6, xy[1] + 4), text, fill=(230, 230, 235))


def build_contact_sheet(guide, cells, out_path, cols=3, cell_w=512):
    """足場＋結果画像を並べたコンタクトシートを作る。
    cells: [(path, label_str), ...]（先頭に足場を入れて呼ぶ）"""
    cell_h = round(cell_w * 9 / 16)
    strip = 20  # ラベル帯
    pad = 8
    n = len(cells)
    rows = math.ceil(n / cols)
    W = cols * cell_w + (cols + 1) * pad
    H = rows * (cell_h + strip) + (rows + 1) * pad
    sheet = Image.new("RGB", (W, H), (12, 12, 14))
    draw = ImageDraw.Draw(sheet)

    for idx, (path, label) in enumerate(cells):
        r, c = divmod(idx, cols)
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + strip + pad)
        try:
            im = Image.open(path).convert("RGB").resize((cell_w, cell_h))
            sheet.paste(im, (x, y))
        except Exception as e:
            draw.rectangle([x, y, x + cell_w, y + cell_h], fill=(40, 20, 20))
            draw.text((x + 8, y + 8), f"(load失敗) {e}", fill=(255, 180, 180))
        _label(draw, (x, y + cell_h), label, cell_w)

    sheet.save(out_path)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--guide", required=True, help="足場画像(room_depth.pyの出力)")
    ap.add_argument("--prompt", required=True, help="描いてほしいシーン(英語が無難)")
    ap.add_argument("--negative", default=generate.DEFAULT_NEG)
    ap.add_argument("--n", type=int, default=10, help="生成枚数(既定10=ゲートの母数)")
    ap.add_argument("--strength", type=float, default=0.7,
                    help="角度の効き(0.0〜1.0)。守られない→上げ / 固い・線残り→下げ")
    ap.add_argument("--seed-start", type=int, default=1000,
                    help="開始seed。i枚目は seed_start+i(固定=再現可能)")
    ap.add_argument("--max-retries", type=int, default=3,
                    help="1枚あたりの上限リトライ回数(無限ループ禁止)")
    ap.add_argument("--cols", type=int, default=3, help="コンタクトシートの列数")
    ap.add_argument("--outdir", default=None,
                    help="出力先。既定は phase0_<足場名>_<時刻>/")
    a = ap.parse_args()

    if not os.environ.get(generate.KEY_ENV):
        sys.exit(f"✗ {generate.KEY_HELP}")
    if not os.path.exists(a.guide):
        sys.exit(f"✗ 足場画像が見つかりません: {a.guide}（先に room_depth.py を実行）")

    base = os.path.splitext(os.path.basename(a.guide))[0]
    outdir = a.outdir or f"phase0_{base}_{time.strftime('%m%d_%H%M%S')}"
    os.makedirs(outdir, exist_ok=True)

    print(f"■ Phase 0 検証 : 足場={a.guide}  枚数={a.n}  strength={a.strength}")
    print(f"  プロンプト: {a.prompt}")
    print(f"  出力先    : {outdir}/\n")

    cells = [(a.guide, "SCAFFOLD (target angle)")]
    counts = {"ok": 0, "filtered": 0, "failed": 0}

    for i in range(a.n):
        seed = a.seed_start + i
        print(f"[{i+1}/{a.n}] seed={seed} 生成中…")
        content, meta = generate.generate_with_retry(
            a.guide, a.prompt, negative=a.negative, strength=a.strength,
            seed=seed, max_retries=a.max_retries)
        status = meta["status"]
        counts[status] = counts.get(status, 0) + 1

        img_path = os.path.join(outdir, f"gen_{i:02d}_seed{meta['seed']}.png")
        if content is not None:
            with open(img_path, "wb") as f:
                f.write(content)
            label = f"#{i:02d} seed={meta['seed']} {status}"
            cells.append((img_path, label))
            mark = "✓" if status == "ok" else "△"
            print(f"    {mark} {status} → {os.path.basename(img_path)}")
        else:
            print(f"    ✗ failed: {meta.get('error')}")

        # 再現用メタ(サイドカー)。キー・元画像は含めない。
        meta_full = {"index": i, "guide": a.guide, "prompt": a.prompt,
                     "negative": a.negative, "strength": a.strength,
                     "provider": "comfy", "model": "stability", "control": "structure",
                     "guide_kind": "depth", **meta}
        with open(img_path + ".meta.json", "w", encoding="utf-8") as mf:
            json.dump(meta_full, mf, ensure_ascii=False, indent=2)

    sheet_path = os.path.join(outdir, "contact_sheet.png")
    build_contact_sheet(a.guide, cells, sheet_path, cols=a.cols)

    print("\n── 結果 ──────────────────────────────")
    print(f"  ok={counts['ok']}  filtered={counts['filtered']}  failed={counts['failed']}")
    print(f"  コンタクトシート: {sheet_path}")
    print("\n▶ 判定(§19 成功ゲート):")
    print("   コンタクトシートを開き、各生成が足場(左上)の角度に概ね一致するか目視。")
    print("   ≥6/10 が一致 かつ 足場の線/格子が残っていない → 合格。")


if __name__ == "__main__":
    main()
