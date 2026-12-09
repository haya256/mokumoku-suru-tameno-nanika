"""キャラクターのスプライトシートを、余白つきの等間隔のマス目に並べ直す。

AI で作ったシートは、キャラがマス目の線にきっちり沿っていない。そのまま 9列×6行で
等分して切り取ると、持ち物(キーボード・植木鉢など)がとなりのマスにはみ出して映り込む。
このスクリプトは、絵のつながった部分(不透明なピクセルのかたまり)を1つずつ見つけて、
どのマスのキャラのものかを、かたまりの重心で決める。そのうえで、1ポーズずつ新しいマスの
真ん中(左右)・下寄せ(足もと)に置き直す。

出力も 9列×6行なので、CSS(background-size: 900% 600%)は変えなくてよい。

使い方(Pillow が必要。アプリ本体の依存には入れていない):
    python tools/repack_chara_sheet.py assets/chara-image-1.png out.png
    python tools/repack_chara_sheet.py in.png out.png --cell 120x180 --bottom 6
"""
import argparse
import sys
from collections import deque

from PIL import Image

COLS, ROWS = 9, 6
ALPHA_MIN = 16  # これより薄いピクセルは背景とみなす


def find_blobs(alpha, w, h):
    """不透明なピクセルの、上下左右でつながったかたまりを返す。
    各かたまりは (ピクセル数, 重心x, 重心y, 左, 上, 右, 下) と、ピクセルの番号のリスト。"""
    seen = bytearray(w * h)
    blobs = []
    for start in range(w * h):
        if seen[start] or alpha[start] < ALPHA_MIN:
            continue
        seen[start] = 1
        queue = deque([start])
        pixels = []
        while queue:
            p = queue.popleft()
            pixels.append(p)
            x, y = p % w, p // w
            for q in (p - 1 if x > 0 else -1, p + 1 if x < w - 1 else -1,
                      p - w if y > 0 else -1, p + w if y < h - 1 else -1):
                if q >= 0 and not seen[q] and alpha[q] >= ALPHA_MIN:
                    seen[q] = 1
                    queue.append(q)
        xs = [p % w for p in pixels]
        ys = [p // w for p in pixels]
        blobs.append((pixels, sum(xs) / len(xs), sum(ys) / len(ys),
                      min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    return blobs


def repack(src, cell_w, cell_h, bottom, min_blob=3):
    w, h = src.size
    alpha = src.getchannel("A").tobytes()
    src_cw, src_ch = w / COLS, h / ROWS

    # マスごとに、そのマスのキャラのかたまりを集める
    cells = {}
    for pixels, cx, cy, x0, y0, x1, y1 in find_blobs(alpha, w, h):
        if len(pixels) < min_blob:
            continue  # 1〜2ピクセルだけの点は、生成のときのノイズなので捨てる
        key = (min(int(cy // src_ch), ROWS - 1), min(int(cx // src_cw), COLS - 1))
        cells.setdefault(key, []).append((pixels, x0, y0, x1, y1))

    missing = [(r, c) for r in range(ROWS) for c in range(COLS) if (r, c) not in cells]
    if missing:
        sys.exit(f"キャラが見つからないマスがあります(行, 列): {missing}")

    out = Image.new("RGBA", (cell_w * COLS, cell_h * ROWS), (0, 0, 0, 0))
    src_px = src.load()
    report = []
    for (r, c), blobs in sorted(cells.items()):
        x0 = min(b[1] for b in blobs)
        y0 = min(b[2] for b in blobs)
        x1 = max(b[3] for b in blobs)
        y1 = max(b[4] for b in blobs)
        bw, bh = x1 - x0, y1 - y0
        if bw > cell_w or bh > cell_h - bottom:
            sys.exit(f"マス(行{r}, 列{c})のポーズ {bw}x{bh} が、新しいマス {cell_w}x{cell_h} に入りません")
        # 左右は真ん中、上下は足もと(下端)をそろえる
        dx = c * cell_w + (cell_w - bw) // 2 - x0
        dy = r * cell_h + cell_h - bottom - bh - y0
        # かたまりのピクセルだけを写す(となりのキャラのはみ出しは、そのキャラのマスへ行く)
        layer = Image.new("RGBA", src.size, (0, 0, 0, 0))
        lp = layer.load()
        for pixels, *_ in blobs:
            for p in pixels:
                x, y = p % w, p // w
                lp[x, y] = src_px[x, y]
        out.alpha_composite(layer.crop((x0, y0, x1, y1)), (x0 + dx, y0 + dy))
        report.append((r, c, bw, bh))
    return out, report


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--cell", default="120x180", help="新しい1マスの大きさ(幅x高さ)。縦横比は 2:3 にする")
    ap.add_argument("--bottom", type=int, default=6, help="足もとの下にあける余白(ピクセル)")
    ap.add_argument("--min-blob", type=int, default=3,
                    help="これより小さい(ピクセル数)かたまりはノイズとして捨てる。0 なら全部残す")
    args = ap.parse_args()
    cell_w, cell_h = (int(v) for v in args.cell.lower().split("x"))

    src = Image.open(args.src).convert("RGBA")
    out, report = repack(src, cell_w, cell_h, args.bottom, args.min_blob)
    out.save(args.dst, optimize=True)
    widest = max(report, key=lambda t: t[2])
    tallest = max(report, key=lambda t: t[3])
    print(f"{args.dst}: {out.size[0]}x{out.size[1]}(1マス {cell_w}x{cell_h})、{len(report)} ポーズ")
    print(f"いちばん幅の広いポーズ: 行{widest[0]} 列{widest[1]} {widest[2]}px / "
          f"いちばん背の高いポーズ: 行{tallest[0]} 列{tallest[1]} {tallest[3]}px")


if __name__ == "__main__":
    main()
