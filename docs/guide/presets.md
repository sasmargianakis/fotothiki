# Presets

[User guide](README.md) › Presets

A preset gives a photo a finished look in one click: a film look, black and white, a warmer evening.
Fotothiki reads Lightroom's develop presets (`.lrtemplate` and `.xmp` files), so the packs you already have,
or find on the web, work here. You can put a preset on one photo, on the photos you select, or on a whole
folder.

## 1. Import your presets

Open a photo and press the **Presets** button on the right rail (the stack of layers). Press **Import
presets…** at the bottom of the panel and choose:

- a pack as you downloaded it: a `.zip`, `.rar`, `.7z` or `.tar` file,
- a folder of presets, or
- single `.lrtemplate` or `.xmp` files.

You can also drop any of these on the panel. There is nothing to unpack or sort first.

Fotothiki tells you what it took in. Each folder of the pack becomes a group. Brush presets and print
templates are not looks for a photo, so they are left out and counted. Importing the same pack twice adds
nothing twice.

![The result of an import: how many presets were added, and what was skipped](../images/guide/presets-02-imported.jpg)

A `.zip` or `.tar` always opens. For a `.rar` or `.7z` file the computer needs a program that unpacks them
(unar, 7-Zip or unrar; macOS and recent Windows usually have one built in). If there is none, Fotothiki says so: unpack the
file yourself and import the folder.

## 2. Browse them

The panel lists your groups with the number of presets in each. Click a group to open it, or type in
**Search presets** to find a preset by name in every group.

![The Presets panel with the Film group open](../images/guide/presets-01-panel.jpg)

Rest the pointer on a preset for a moment and the photo shows it. Move away and the photo is as it was.
Nothing is saved while you only look.

## 3. Put a preset on the photo

Click a preset. It gets a tick, and the top of the panel says which preset is on the photo.

![A preset applied: it is ticked, and named at the top of the panel](../images/guide/presets-03-applied.jpg)

- A preset only changes what it sets. The photo keeps its crop, its removed spots and its lens correction,
  and any slider the preset does not mention.
- You can go on from there: open **Edit** or **Effects** and move the sliders the preset set. The rest of the
  preset stays.
- **Remove preset** takes the preset's colours off again. The Light and Effects sliders it moved stay where
  they are; **Reset** on the Edit panel puts those back too. A white balance you set yourself stays. If the
  preset is no longer in your list, its own white balance shift stays too; **As shot** on the Edit panel clears it.
- Some presets ask for things Fotothiki does not take from a preset, such as sharpening, graduated filters or a lens
  profile. A small note under the preset names them. The rest of the preset is applied.

A preset can also apply tone curves, colour mixing, black and white, split toning and a white
balance shift. Lightroom and Fotothiki process colours differently, so check the preview before
applying a look to a whole folder.

### What comes over from Lightroom

| In the preset | In Fotothiki |
|---|---|
| Exposure, Whites, Blacks, Dehaze, Vibrance, Saturation | The same value |
| Contrast, Highlights, Shadows, Vignette, Grain, luminance noise reduction | Scaled to fit Fotothiki's own sliders |
| Clarity | Becomes Texture, at half the strength |
| Tone curves, colour mixer (HSL), black and white mix, split toning | Applied with the preset; there are no sliders to change them |
| White balance | Only a shift, warmer or cooler. It moves the [Temperature and Tint](edit.md#white-balance) sliders. A fixed temperature is left out, and the note says so |
| Sharpening above the default, masks, gradients and brushes, camera calibration, lens corrections, Auto tone | Left out, and named in the note. You can [sharpen](edit.md#effects) the photo and, for RAW, [use a lens profile](edit.md#lens-correction) yourself |
| Camera profile or Look, the Texture slider, midtone and global colour grading | Left out without a note |

A preset is a look, not your saved edits: Fotothiki does not read a Lightroom catalogue. See
[Switching from Lightroom](../switching-from-lightroom.md).

## 4. Put a preset on many photos

Select the photos in the grid, right-click one of them and choose **Apply preset…**. Pick the preset on the
left; on the right you see the first selected photo before and after.

![Apply a preset to three selected photos, with before and after](../images/guide/presets-04-many.jpg)

Press **Apply to 3 photos**. A bar at the bottom says what was done. **Undo** gives every photo the look it
had before.

![The three photos with the preset, and the bar with Undo](../images/guide/presets-05-many-done.jpg)

In the Presets panel you can also right-click a preset and choose **Apply to the selected photos**.

## 5. Put a preset on a whole folder

Right-click a folder in the folder list and choose **Apply preset to folder…**. Tick **Include subfolders**
to take the folders inside it too; the button says how many photos will change. A large folder shows its
progress, and **Cancel** stops it: the photos already done keep the preset until you press **Undo**.

![Apply a preset to every photo of a folder](../images/guide/presets-06-folder.jpg)

## 6. Export presets

Press **Export…** in the panel, or right-click a preset or a group. Choose the selected preset, its group
or all presets, and where to save the zip.

![Export presets: one, a group or all](../images/guide/presets-07-export.jpg)

The zip holds the original Lightroom files in their groups. Import it in Fotothiki on another computer, or
in Lightroom.

## 7. Delete presets

Right-click a preset and choose **Delete**. It goes at once, and **Undo** in the panel brings it back.
**Delete group…** on a group asks first.

Deleting a preset never changes a photo: photos that already use it keep their look.

## Good to know

- Your original photos are never changed. A preset's look is saved beside the photo with its other edits.
- **Copy edit settings** and **Paste** carry a preset's look to other photos, like the sliders.
- Presets are kept on this computer. To use them on another one, export them here and import them there.
- Presets are chosen on a computer. The Android app and the web app have no list of presets.

Next: [Crop and straighten](crop.md).
