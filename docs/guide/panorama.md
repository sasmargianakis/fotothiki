# Panorama

[User guide](README.md) › Panorama

Join several overlapping photos into one wide picture. Fotothiki lines the photos up, evens out their
brightness, hides the joins and cuts the uneven edges away. Everything happens on your computer, and the
single photos are never changed.

## Take the photos

Stand in one place and turn the camera between shots, so that each photo shares about a third of its
picture with the next one. Photos taken from different places, for example after a few steps to the side,
do not fit together cleanly: things near the camera show a soft double edge where two photos meet.

## Merge them

In the grid, select at least two overlapping photos (Ctrl + click or Shift + click), right-click one of them and choose
**Merge 5 photos into a panorama…**. The number is how many you selected. A RAW photo and its JPEG are one
shot: when both are selected, only the RAW is used.

![Five photos selected in the grid with Merge 5 photos into a panorama… in the right-click menu](../images/guide/panorama-01-menu.jpg)

The **Panorama** window looks at small copies of the photos, which takes a few seconds, and shows the
joined picture.

![Panorama preview with Auto crop on and the new JPEG filename below the picture](../images/guide/panorama-02-preview.jpg)

- **Auto crop** is ticked: the picture is cut to the largest clean rectangle, with no empty corner. Untick
  it to keep the whole joined picture; a dashed line then shows where Auto crop would cut, and the empty
  corners stay black in the saved picture.
- The line under the picture gives the size the panorama will have.
- A photo that shares nothing with the others is named above the picture and left out. The button then
  reads **Create panorama from 4 photos**. When none of the photos overlap, the window says so and nothing
  is made.

![With Auto crop off, the dashed rectangle shows which parts of the coast the crop would keep](../images/guide/panorama-03-crop.jpg)

Press **Create panorama**. A bar shows which photo is being joined; five 24-megapixel photos take about
ten seconds. **Cancel** stops it and writes nothing.

## The new photo

The panorama is a new JPEG next to the first photo, named after it: `IMG_1234-Pano.jpg`. A name that is
taken is never replaced; the panorama gets `-2`. It has the first photo's date, so it sorts next to the
photos it was made from, and it shows in the grid, selected.

It is made from the photos as the camera took them, without their edits. It starts with the look of the
first photo, including its Light and Effects sliders and any [preset](presets.md). You can change
them like on any photo. If the result would exceed 64 megapixels, Fotothiki joins the photos at a
smaller size.

## Keep or remove the single photos

Right after the panorama is added, Fotothiki asks: **Move the 5 single photos to the Trash?**

![After the merge, Keep the photos is selected by default](../images/guide/panorama-04-keep.jpg)

- **Keep the photos** is the default. Enter or Esc keeps everything.
- **Move to Trash** moves the photos that went into the panorama, and their edits, to the system Trash,
  the same as Delete. They can be put back from there. Photos that were left out are not touched.

## Not in this version

Choosing the projection, panoramas on the phone or in the web app, and saving the panorama as a RAW file.

Next: [Remove spots](remove.md).
