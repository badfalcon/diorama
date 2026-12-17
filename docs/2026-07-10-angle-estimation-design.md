# 参照写真からの角度推定 → モードA パイプライン — 設計

日付: 2026-07-10
フェーズ: Phase 0 合格後の MVP（次の一手）

## 背景 / なぜやるか

Phase 0 で「線足場を送れば生成が角度（1点・2点）を守る」ことを実証した。次は
CLAUDE.md「次にやること②」＝**参照写真から角度を自動推定し、その角度で線足場を
組んで生成する**モードA パイプライン。これで「角度をCLIで手打ち」から「好きな部屋
写真の"撮られ方"を再現」へ進む。

推定は "壊れうる部品"（CLAUDE.md 明記）。既存の synthetic-angle 経路（`room_lines.py`
＋`generate.py`）を壊さず、その前段に足す。全角度に手動オーバーライドを残す。

## 依存・方針（Hard constraints 準拠）

- **`opencv-python` のみ追加**（contrib 不使用＝制約2の許可依存）。直線検出は
  `LSD → HoughLinesP` フォールバック（contrib 専用 FastLineDetector は使わない）。
- **mediapipe は入れない**（制約2）。人物マスク省略。参照は「部屋写真（人物が
  大きく写らないもの）」推奨と明記。
- **プライバシー（モードA）厳守**: 推定は完全ローカル(CPU)。API へは既存
  `generate.py` 経由で**合成足場＋テキストのみ**送信。参照写真のピクセルは送らない。

## 新モジュール `estimate_angle.py`

`parallax-bg/estimate_cam.py` の核を移植し、yaw を追加する。

- 直線検出 → セグメント特性(`seg_props`) → **RANSAC 直交消失点**
  (`vp_consistency`/`fit_vp`/`ransac_vps` を移植)。
- **hfov**: 有限な直交VPペアの焦点距離から(`focal_from_pair`)。正面写真で VP が
  無限遠 → **復元不能を検知**し手動 `--hfov` にフォールバック。
- **pitch・roll**: 垂直VPから(`orientation_from_vertical` を移植)。y下向き規約は
  `room_lines.py`/`room_depth.py` と一致させる。
- **yaw（新規）**: 水平VPの方向をカメラ座標で求め、水平面上の方位角として導出。
  **yaw=0 が1点透視（水平VPが画像中心＝principal point 付近）に対応する規約**。
  既に RANSAC で水平VP方向は得ているので、そのカメラ空間方向を焦点 f で正規化し
  azimuth を取る。roll・pitch を除いた水平成分から算出。
- 出力: `hfov/pitch/yaw/roll/confidence/note` ＋ **デバッグ重畳PNG**（検出線・VP可視化）。
  roll が閾値超で「カメラが傾いている」警告（room_lines は水平前提）。
- **全角度に手動オーバーライド** `--hfov/--pitch/--yaw`。推定失敗時も手で通せる。

## 統合（end-to-end）

`estimate_angle.py` に `--generate` を持たせ、
**参照写真 → 推定 → `room_lines.make_room_lines` で線足場 → `generate.generate_structure`
→ 背景**を1コマンドで。既定は推定＋角度表示のみ、`--generate` で通し生成。
`room_lines.py`/`generate.py` を関数として再利用（単一ソース）。

- 部屋寸法(room_w/h/d・cam_height)は1枚からは復元不能 → **既定値＋手動**（角度が
  "撮られ方"、寸法は"見た目"の自由パラメータ、という前回踏襲）。

## テスト（CLAUDE.md テスト期待に対応。ここで `tests/` を新設）

- **角度復元ユニットテスト** `tests/test_estimate.py`: `room_lines.make_room_lines`
  で既知 hfov/pitch/yaw の合成線シーンを描く → その画像を推定に通し、復元誤差が
  許容内か検証（合成なので真値既知）。直線が無い画像でフォールバック発動も確認。
- **プライバシーテスト** `tests/test_privacy.py`: `requests.post` をモックし、
  `generate_structure` が送る files/data に参照写真バイト列が含まれないこと（モードA）を
  検証。
- 実行: `python -m pytest`（pytest を dev 依存として追加、または unittest で書く）。

## スコープ外（YAGNI）

webカメラ入力（`--image` のみ）、人物マスク、GUI、検証ループ、roll 補正（警告のみ）、
高精度推定オプション（GeoCalib 等）。

## 変更ファイル

- 新規: `estimate_angle.py`、`tests/test_estimate.py`、`tests/test_privacy.py`。
- 修正: `requirements.txt`（opencv-python 追加）、`README.md`/`CLAUDE.md`
  （推定の使い方・状態を反映）。
