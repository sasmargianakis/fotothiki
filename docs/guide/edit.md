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
put it back to 0. **Reset** at the top puts them all back, with the white balance and the lens correction, and
takes a [preset](presets.md)'s colours off.

![The sliders set by hand: highlights down, shadows up](../images/guide/edit-03-sliders.jpg)

## 4. Compare with the original

Hold the **\\** key, or press the before button at the bottom right, to see the photo before your edits.
The word *Before* shows in the corner.

![The same photo shown before editing](../images/guide/edit-04-before.jpg)

## 5. Use the same edits on other photos

Press **Copy edit settings** at the bottom (Ctrl + C). Then select other photos in the grid, or open
another photo, and press **Paste** (Ctrl + V). The Light and Effects sliders, the
[white balance](#white-balance) and the lens correction are pasted, and the look of a [preset](presets.md) if the
photo has one; each photo keeps its own crop and removed spots.

![Copy edit settings pressed: Paste is now available](../images/guide/edit-05-copy.jpg)

## White balance

If the colours look too yellow, too blue or too green, open **White balance** under Light. It works on RAW and JPEG.

- **Temperature** makes the photo cooler (left, blue) or warmer (right, yellow).
- **Tint** moves it towards green (left) or magenta (right).
- **As shot** puts both back to 0, which is the photo as the camera recorded it.

**Pick a neutral** sets both for you. Press it, then click something in the photo that should be grey or white, such
as a stone, a road or a white shirt in the shade. A circle shows the spot enlarged, and the small square in it is what
gets measured. A spot that is nearly black or burnt out cannot be measured, and a message says so. **Esc** or
**Cancel** leaves the photo as it was.

Small steps are enough for most photos. The far ends are for strong casts, such as a photo taken under a lamp with the
camera set to daylight, or one taken some metres under water. Deeper down the red is gone, and some of the cast stays.

Beyond 100 the shift needs Fotothiki 2.6.0 or later on every device: an older version shows the photo with 100, and
saves 100 if you edit the photo there.

![Pick a neutral: the circle enlarges the stones under the pointer](../images/guide/edit-11-white-balance.jpg)

**Auto** does not change the white balance. A [preset](presets.md) that shifts it moves these same two sliders.

## Image details

Open the **Image details** section under White balance to see the camera, lens, aperture, shutter speed, ISO,
focal length, flash, white balance, the date it was taken, the size and the file. They are read from the
file; nothing can be changed here.

![The Image details section](../images/guide/edit-06-details.jpg)

## Lens correction

Open the **Lens correction** section at the bottom of the Edit panel. It has two corrections, and a photo can have only
one of them at a time.

### Use lens profile (RAW)

Most lenses bend straight lines a little, leave thin red or blue lines along sharp edges near the corners, and make the
corners darker. Tick **Use lens profile** to correct that. The name under it is the lens, and under that is where the
profile comes from:

- **Stored in this photo by the camera:** many Sony cameras store the correction for the lens inside each RAW file
  (`.ARW`). It is always used first.
- **Lensfun database:** for other RAW photos Fotothiki looks for your camera and lens in the database of the
  [Lensfun](https://lensfun.github.io/) project, which comes with the app. It has measurements for many cameras and lenses,
  from Canon, Nikon, Fujifilm, Sony, Sigma, Tamron and others, but not for all.

What it corrects:

- **Straighten lines** makes bent lines straight. The edges of the photo move a little.
- **Remove colour fringes** makes the coloured lines weaker. They do not always go away completely.
- **Brighten dark corners** makes the corners as bright as the middle, or close to it.

Untick one of the three if you do not want it. **Not measured for this lens** under one of them means that the database
has no numbers for it. The tick is off until you set it, on every photo. To correct more photos, use
**Copy edit settings** and **Paste**: each photo gets the correction for its own lens. A photo whose lens is not certain
is left as it is.

![A Sony RAW photo with its own lens profile in use](../images/guide/edit-12-lens-profile.jpg)

JPEG photos are left out, because cameras often correct a JPEG themselves.

#### When you have to choose the lens

Fotothiki never guesses. When it is not sure, the tick is grey:

- **More than one lens fits:** the photo does not say enough. Many Nikon cameras only write numbers such as
  "24-70mm f/2.8", which several lenses share.
- **No profile for** your lens: it is not in the database under that name, or it was not measured for a sensor as large as
  yours or at this focal length.

Click **Choose lens…**, type a part of the name, click your lens and then **Use this lens**. At the right you see what was
measured for it. **Use for every photo taken with this camera and lens** remembers your choice on this computer. It does
not change any photo: that happens only where you tick **Use lens profile**. If a photo does not name its lens at all, the
choice is for that photo only. If the wrong lens was found, use **Change lens…**.

![The Choose lens window, with what was measured for each lens](../images/guide/edit-13-choose-lens.jpg)

Choose only the lens you really used. The profile of another lens makes the photo worse. When the camera itself is not in
the database, there is no profile to choose.

The phone and the web app show the photo corrected, without a tick for it. Fotothiki 2.5.1 and older ignore the profile
and drop it when they save the photo, so update every device before you use it.

### Fix wide-angle distortion (action cameras)

Photos from GoPro, DJI and other action cameras, and from ultra-wide phone lenses, bend straight lines such
as the horizon. Tick **Fix wide-angle distortion**.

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
- **Sharpen** makes fine detail crisper, for RAW and JPEG. Between 25 and 50 suits most photos.
- **Protect smooth areas** keeps skies, skin and noise out of the sharpening. It starts at 30 and works only while
  Sharpen is above 0. Raise it if a sky or a high-ISO photo gets grainy; at 100 only clear edges are sharpened.
- **Denoise** smooths noise from high ISO.

Zoom to 100 % to judge sharpening and noise. When the whole photo is fitted to the window, you see them as they would
look in an export of that size, so the difference is smaller. **Reset** puts Protect smooth areas back to 30 and the rest
to 0.

The phone and the web app show the sharpening and keep it when you edit there, but have no slider for it. Fotothiki 2.5.1
and older do not know it: they show the photo without it, and drop it if you edit the photo there.

![The Effects panel before any change](../images/guide/edit-09-effects-panel.jpg)

![Texture, Dehaze, Vignette, Glow, Sharpen and Denoise applied](../images/guide/edit-10-effects.jpg)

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

- White balance is a shift from what the camera recorded. There is no temperature in Kelvin, no list such as
  Daylight or Cloudy, and no automatic white balance.
- There are no masks, gradients or brushes for local adjustments. Sharpening has no radius, and exports get no extra
  sharpening for their size.
- Lens profiles are for RAW photos, from the file itself or from the Lensfun database. Adobe's lens profiles (`.lcp`) cannot be
  used, and you cannot make a profile of your own.
- Colours are worked on and exported in sRGB. A JPEG or TIFF in a wider profile, such as Adobe RGB or Display P3,
  is read as if it were sRGB, so its colours can look different.

If your work depends on one of these, [darktable](https://www.darktable.org/) or
[RawTherapee](https://www.rawtherapee.com/) may suit you better. They are also free software.

Next: [Presets](presets.md).
