# Organise

[User guide](README.md) › Organise

Fotothiki works on your real folders. Moving, renaming and deleting here does the same on disk. A photo
always takes its edits, its RAW + JPEG partner and its `_edited.jpg` copy with it. A name that is already
taken gets `-2` added; nothing is overwritten. Every move and rename can be undone from the bar that
appears afterwards.

There is no catalogue to import into. Edits, tags and names are small files in a hidden `.fotothiki` folder beside
the photos, so they travel with the folder. Fotothiki also keeps an index on this computer to search tags and
people quickly; it is made from those files and can be made again.

## Move photos to another folder

**Drag** the selected photos onto a folder in the folder list, or use **Cut and Paste**:

1. Select the photos and press **Ctrl + X** (or right-click › *Cut*). They are dimmed and a bar says how
   many are cut.

   ![Two photos cut, with the bar](../images/guide/org-01-cut.jpg)

2. Right-click the folder they should go to and choose *Paste*, or open that folder and press **Ctrl + V**.
3. A bar confirms the move. **Show** opens the folder; **Undo** moves the photos back.

   ![The bar after a move, with Show and Undo](../images/guide/org-02-moved.jpg)

## Move photos to a new folder

1. Select the photos, right-click one of them and choose **Move to new folder…**.

   ![The photo's right-click menu](../images/guide/org-03-photo-menu.jpg)

2. Type the new folder's name and press **Create and move**. The folder is made inside the open folder
   and the photos are moved into it.

   ![The Move to new folder dialog](../images/guide/org-04-new-folder.jpg)

## Rename a photo

1. Select the photo and press **F2** (or right-click › *Rename…*).
2. Type the new name. The dialog lists every file that is renamed with it, such as the JPEG of a
   RAW + JPEG pair; their edits follow.

   ![The Rename photo dialog](../images/guide/org-05-rename.jpg)

3. A bar confirms the rename, with **Undo**.

   ![The bar after a rename](../images/guide/org-06-renamed.jpg)

## Folders

Right-click a folder in the list for its menu: **New folder…**, **Rename…**, **Cut folder** (then *Paste
folder here* on another folder, or Ctrl + V), **Add to favorites**, **Show in file manager** (**Show in Explorer** on Windows), **Refresh**
(to see changes made outside the app), **Find duplicates…** and **Move to Trash…**.

![A folder's right-click menu](../images/guide/dup-00-menu.jpg)

| New folder | Rename folder |
|---|---|
| ![The New folder dialog](../images/guide/org-08-new-folder.jpg) | ![The Rename folder dialog](../images/guide/org-09-rename-folder.jpg) |

A cut folder is dimmed until you paste it somewhere, and the bar lets you cancel.

![A folder cut, with the bar](../images/guide/org-10-cut-folder.jpg)

## Delete photos

Select the photos (or open one) and press **Delete** or Backspace, or right-click › *Move to Trash…*. The
app asks first. The photos and their edits go to the system **Trash**, so you can still get them back from
there. Fotothiki never deletes a photo for good.

![Move to Trash asks first](../images/guide/org-11-delete.jpg)

## Find duplicates

Right-click a folder and choose **Find duplicates…** (see the menu above). Fotothiki looks for identical
files, edited copies (such as `name_edited.jpg` next to `name.jpg`) and the same shot saved under another
name, and compares how alike they look.

1. The results are grouped: *Identical files*, *Edited copy, looks the same*, *slight change*, *clearly
   edited*, *cropped*, and *Same shot, other name*. Click a group to see its pairs.
2. For each pair the app marks one to **Keep** and one to **Trash**. *In this list keep* sets every pair at
   once (originals, copies or both). Click a photo to change one pair.

   ![The duplicates in a folder, grouped](../images/guide/dup-01-list.jpg)

3. Double-click a pair to compare the two side by side. Press **1** to keep the left, **2** the right,
   **B** both, and the arrow keys for the next pair. Esc goes back to the list.

   ![Two copies compared side by side](../images/guide/dup-02-compare.jpg)

4. Press **Move … to Trash** to move the ones marked *Trash* to the system Trash. **Done** closes the page.

Next: [Tags](tags.md).
