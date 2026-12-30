# Edit

[User guide](README.md) › Edit

Open a photo and the **Edit** panel is on the right (the sliders button at the top of the right rail).
Every change shows at once and is saved by itself. There is no Save button.

## 1. Start from the photo as it is

![A RAW photo open with the Edit panel](../images/guide/edit-01-panel.jpg)

## 2. Press Auto

**Auto** reads the photo's histogram and sets the six Light sliders for you. It is a good starting point;
you can change any slider afterwards.

![After Auto: the sliders have moved](../images/guide/edit-02-auto.jpg)

## 3. Fine-tune with the sliders

- **Exposure** makes the whole photo brighter or darker.
- **Contrast** spreads the tones apart or brings them together.
- **Highlights** and **Shadows** recover the bright and dark parts.
- **Whites** and **Blacks** set the brightest and darkest points.

Drag a slider, or click it and use the arrow keys (Shift + arrow for bigger steps). Double-click a slider to
put it back to 0. **Reset** at the top puts them all back, and takes a [preset](presets.md)'s colours off.

![The sliders set by hand: highlights down, shadows up](../images/guide/edit-03-sliders.jpg)

## 4. Compare with the original

Hold the **\\** key, or press the before button at the bottom right, to see the photo before your edits.
The word *Before* shows in the corner.

![The same photo shown before editing](../images/guide/edit-04-before.jpg)

## 5. Use the same edits on other photos

Press **Copy edit settings** at the bottom (Ctrl + C). Then select other photos in the grid, or open
another photo, and press **Paste** (Ctrl + V). The Light and Effects sliders and the lens correction are
pasted, and the look of a [preset](presets.md) if the photo has one; each photo keeps its own crop and
removed spots.

![Copy edit settings pressed: Paste is now available](../images/guide/edit-05-copy.jpg)

## Image details

Open the **Image details** section under Light to see the camera, lens, aperture, shutter speed, ISO,
focal length, flash, white balance, the date it was taken, the size and the file. They are read from the
file; nothing can be changed here.

![The Image details section](../images/guide/edit-06-details.jpg)

## Lens correction for action cameras

Photos from GoPro, DJI and other action cameras, and from ultra-wide phone lenses, bend straight lines such
as the horizon. Open **Lens correction** and tick **Fix wide-angle distortion**.

![An action-camera photo before the fix](../images/guide/edit-07-lens-off.jpg)

The horizon and the cliff straighten. **Amount** sets how much of the correction is used; **Trim the curved
edges** cuts away the curved border the correction leaves.

![The same photo with the distortion fixed](../images/guide/edit-08-lens-on.jpg)

## Effects

The **Effects** button on the right rail (the sparkle) opens a second panel:

- **Texture** brings out fine detail such as rock and water.
- **Dehaze** cuts through haze and adds depth to distant hills.
- **Vignette** darkens (or lightens) the corners.
- **Grain** adds film-like grain.
- **Glow** gives the light areas a soft glow.
- **Denoise** smooths noise from high ISO. Zoom to 100 % to judge it.

![The Effects panel, all at 0](../images/guide/edit-09-effects-panel.jpg)

![Texture, Dehaze, Vignette and Glow applied](../images/guide/edit-10-effects.jpg)

## Which files open

| Kind | File types |
|---|---|
| RAW | Sony `.arw`, Canon `.cr2` and `.cr3`, Nikon `.nef`, Fujifilm `.raf`, Olympus and OM System `.orf`, Panasonic `.rw2`, Pentax `.pef`, Samsung `.srw`, and `.dng` from any maker |
| Pictures | JPEG, PNG, TIFF and WebP |

HEIC, AVIF and video files are not shown.

RAW files are read with LibRaw 0.22, so what counts is whether your camera is in LibRaw's
[list of supported cameras](https://www.libraw.org/supported-cameras). Fotothiki is used every day with Sony ARW
and DNG files. The other formats have had much less testing with real cameras, so open a copy of a few files
from yours before you rely on it. One known gap: Nikon's High Efficiency RAW (HE and HE\*), an option on the
Z 6III, Z 8, Z 9 and Z f, cannot be read.

A stitched panorama saved as DNG that is too large for LibRaw, for example 300 megapixels from Lightroom, opens
at a reduced size, and a note in the view says so.

## What the editor does not do

- There is no white balance slider. A RAW photo opens with the white balance the camera recorded; a
  [preset](presets.md) can shift it.
- There are no masks, gradients or brushes for local adjustments, and no sharpening slider.
- Lens correction straightens wide-angle distortion. It does not use lens profiles.
- Colours are worked on and exported in sRGB. A JPEG or TIFF in a wider profile, such as Adobe RGB or Display P3,
  is read as if it were sRGB, so its colours can look different.

If your work depends on one of these, [darktable](https://www.darktable.org/) or
[RawTherapee](https://www.rawtherapee.com/) may suit you better. They are also free software.

Next: [Presets](presets.md).
