# Pixelizer

Turn any image into crisp retro pixel art: app icons, sprites, avatars and Game Boy-style scenes. You pick the exact output size (16×16, 32×32, 96×64, anything), and an optional, lightweight AI cutout turns photos into transparent icons.

![Pixelizer desktop app](readme_image/pixelizer_ui.png)

## Examples

| Original | Pixel art | Command |
|---|---|---|
| ![](examples/onion.jpg) | ![](examples/onion_icon.png) | `-s 32 --remove-bg --outline -c 12` |
| ![](examples/raspberries.jpg) | ![](examples/raspberries_endesga.png) | `-s 32 --remove-bg --outline --palette endesga-32` |
| ![](examples/pug.jpg) | ![](examples/pug_gameboy.png) | `-s 48 --palette game-boy -d ordered --contrast 1.3` |
| ![](examples/mountain.jpg) | ![](examples/mountain_96x64.png) | `-s 96x64 --fit crop -c 12 -d ordered` |
| <img src="examples/Fortnite.png" width="216"> | <img src="examples/Fortnite_Pixel_8x.png" width="256"> | `-s 32 --fit crop --outline --scale 8` |

The results are shown enlarged with `--scale`; the real files are 32×32, 48×48 and 96×64. The first four example photos come from [Unsplash](https://unsplash.com/license) via picsum.photos.

## Requirements

- Python 3.9+
- `pip install -r requirements.txt` (Pillow, NumPy, and onnxruntime for the optional AI cutout)
- Optional: the AI background-removal model (4.6 MB):

```
python setup_tools.py
```

This downloads [U²-Net-p](https://github.com/xuebinqin/U-2-Net) into `models/`. It runs on the CPU in a fraction of a second. To run it on the GPU instead, install `onnxruntime-directml` (Windows, any DirectX 12 GPU: NVIDIA, AMD or Intel) or `onnxruntime-gpu` (NVIDIA CUDA) in place of `onnxruntime`. The app shows which device it's using.

## Desktop app

Double-click **`pixelizer_gui.pyw`** (or run `python pixelizer_gui.pyw`). Pick an image, drag one onto the window (Windows), or paste one with **Ctrl+V**; set the size and look, and the preview updates live. Then choose a format and hit **Save** (**Ctrl+S**).

- **Size**: type any width × height or click a preset (16 to 128). Leave one side blank to keep the proportions. *Fit* pads, *Crop* fills, *Stretch* distorts.
- **Look**: an automatic palette with N colours, or a classic one (PICO-8, Sweetie 16, Endesga 32, Commodore 64, Game Boy, CGA, 1-bit). You can also add dithering, a 1px outline, and AI background removal.
- **Advanced**: downscale method, contrast, saturation, background fill, trimming and stray-pixel cleanup.
- **Preview**: toggle a pixel grid, or flip to the original to compare.
- **Recolour**: click any colour swatch under the preview to swap that colour everywhere it's used, e.g. turn a blue sky orange. Right-click a swatch to restore it, or use **Reset colours**. Swaps stay while you tweak other settings and are included when you save.
- **Zoom**: scroll over the preview to zoom in on the spot under the mouse (or **Ctrl+=** / **Ctrl+-**), and drag with the middle mouse button, or with the left one in **View**, to move around. **Ctrl+0** or the zoom badge in the corner fits the whole picture again. The zoom is kept while you tweak settings, and **Original** shows the same area.
- **Pencil**: switch the preview to **Pencil** or **Eraser** to edit single pixels; drag to draw lines. **Fill** paints the whole connected area of the colour you click. Click the colour square next to the tools to pick any colour, click a swatch to paint with a palette colour, or right-click a pixel to pick up its colour. **Ctrl+Z** undoes a stroke or fill and **Ctrl+Y** (or **Ctrl+Shift+Z**) redoes it; **Clear paint** removes all edits, and can be undone too. With a background colour set, the eraser paints that colour instead of making a hole. Edits are kept while you tweak colours and are included when you save; changing the size or framing sets them aside, and they come back if you switch back.
- **Export**: PNG, ICO (every size from 16 to 256 px with hard edges, ready for Windows shortcuts), GIF or lossless WebP, enlarged 1× to 16×.
- **Batch**: **Batch…** converts many images at once with the current settings, format and export scale: pick the images, then a folder to save them in. The button shows progress and stops the batch if you click it again. With a fixed palette your colour swaps apply to every image; pencil edits belong to the open picture only.

If the AI model isn't installed yet, the app shows an **Install AI model** button.

### Build a standalone .exe

```
pip install pyinstaller
python build_exe.py
```

This creates `dist/Pixelizer.exe`, a single file you can put anywhere and double-click, with no Python needed. The AI model is looked for in a `models/` folder next to the exe, so either copy `models/` over or click **Install AI model** in the app.

## Command line

```
python pixelize.py photo.jpg                          # -> photo_32x32.png
python pixelize.py photo.jpg -s 64x48 --fit crop      # exact size, cropped to fill
python pixelize.py photo.jpg -s 64x                   # 64 wide, height keeps the aspect
python pixelize.py photo.jpg -p 8                     # every 8x8 source block becomes 1 pixel
python pixelize.py logo.png -s 32 -o logo.ico         # multi-size Windows icon
python pixelize.py cat.jpg -s 48 --remove-bg --outline --scale 8
```

### Batch

Give several files, a folder or a wildcard to convert them all with the same settings:

```
python pixelize.py photos/                            # -> photos/pixelized/<name>_32x32.png
python pixelize.py photos/ -r -s 64 -o sprites/       # subfolders too, same layout under sprites/
python pixelize.py "icons/*.png" -s 32 -f ico -o out/ # every PNG as a Windows icon
python pixelize.py a.jpg b.jpg c.jpg --palette pico-8 -o out/
```

Each image gets its own line as it finishes. A file that can't be converted is reported and skipped, and the exit code is 1 if any failed. Results go next to each named file, or in a `pixelized` folder inside each folder given, unless `-o` names an output folder (created if needed). A folder's `pixelized` results are never picked up again as input, and names that would clash get a number (`a_32x32_2.png`).

| Option | Meaning |
|---|---|
| `-o, --output` | Output file; extension picks the format (`.png .ico .gif .webp .bmp`). Or an output folder |
| `-f, --format` | Format for files named automatically: `png` (default), `ico`, `gif`, `webp` or `bmp` |
| `-r, --recursive` | Include images in subfolders of input folders |
| `-s, --size` | `N` (square), `WxH`, `Wx` or `xH` (keep aspect). Default 32 |
| `-p, --pixel-size` | Instead of `--size`: source pixels per output pixel |
| `--fit` | `fit` (pad), `crop` or `stretch` when the aspect ratio differs |
| `--palette` | `auto`, `pico-8`, `sweetie-16`, `endesga-32`, `c64`, `game-boy`, `cga`, `1-bit` |
| `-c, --colors` | Colours for the auto palette (default 16) |
| `-d, --dither` | `none`, `ordered` (Bayer) or `floyd` (Floyd–Steinberg) |
| `-m, --method` | `smart` (default), `average` or `nearest` |
| `--outline` | 1px dark outline around the shape |
| `--remove-bg` | AI background removal |
| `--contrast`, `--saturation` | Boost before pixelizing (1 = unchanged) |
| `--background` | Fill transparency with a hex colour |
| `--recolor OLD=NEW` | Swap a palette colour, e.g. `--recolor 29adff=ff004d` (repeatable). Each run prints the palette so you know the hex codes |
| `--scale` | Enlarge the saved file N× with hard pixel edges |
| `--no-trim`, `--no-cleanup` | Keep transparent borders / stray single pixels |

## How it works

Shrinking a photo with a normal resize gives a blurry, muddy thumbnail, not pixel art. Pixelizer does this instead:

1. **Palette**: colours are clustered with k-means in [OKLab](https://bottosson.github.io/posts/oklab/), a perceptual colour space, so the chosen colours look distinct to the eye. Alternatively, a fixed retro palette is used.
2. **Smart downscale**: each output pixel looks at the block of source pixels it covers. It takes the colour that *most* of them belong to, not the average, so edges stay sharp and never turn into in-between blends.
3. **Clean-up**: lone stray pixels are replaced by their neighbours' colour, and small specks left by the background cutout are dropped.
4. **Finish**: optional dithering, a 1px outline in the palette's darkest colour, then export with nearest-neighbour scaling so pixels stay square.

### Why there's no Vulkan

The heavy work happens at the *output* resolution (such as 32×32 or 128×128), so a whole render takes well under a second on the CPU. A GPU path would add a large dependency for no visible gain. The one part that benefits from a GPU is the AI model, and onnxruntime's DirectML/CUDA builds already handle that (see Requirements).
