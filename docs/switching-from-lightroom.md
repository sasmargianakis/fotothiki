# Switching from Lightroom

You can move to Fotothiki without moving your photos. What needs care is the work you did in Lightroom: this page
says what comes over, what does not, and how to try it with five photos first.

## What comes over, and what does not

| You have | In Fotothiki |
|---|---|
| Photos in folders on a disk (Lightroom Classic) | Open as they are. Add the folder; nothing is imported or copied, and there is no catalogue to build or load, so you can browse straight away |
| A computer without much power or memory | Enough for browsing. Fotothiki is a small app written in Python: it starts in about a second and uses about 200 MB of memory with a folder of 500 photos open (measured on our Linux desktop). Editing large RAW files takes more |
| Photos only in Adobe's cloud (Lightroom) | Not reachable. Download the originals to a disk first |
| Edits in the catalogue | Not read. Export a finished JPEG of each edited photo you want to keep |
| Develop presets, `.xmp` and `.lrtemplate` | [Imported](guide/presets.md), with a list of what is [left out](guide/presets.md#what-comes-over-from-lightroom) |
| Edited copies named `photo_edited.jpg` | Kept together with `photo.arw` when you move or rename |
| Keywords, stars, colour labels, captions, collections, names of people | Not read. [Tags](guide/tags.md) and [people](guide/people.md) start fresh |
| Stitched panoramas saved as DNG | Open. Very large ones open at a reduced size |

A catalogue holds years of decisions. Keep it, and keep a backup of it, even when you no longer open it every day.

## Try it with five photos

Use copies. Pick five photos you know well: a RAW with a matching JPEG, one with strong edits, one from each camera
you use.

1. **In Lightroom, export finished versions.** Choose JPEG at full size, and name the files with the original name
   followed by `_edited`, for example `DSC01234_edited.jpg`.
2. **Copy the originals and the exports into one new folder.**
3. **[Install Fotothiki](install.md)** and press **Add folder** to open that folder.
4. **Check the RAW files.** Open each one at 100 %. If one does not open, see
   [which files open](guide/edit.md#which-files-open).
5. **Import one preset you use often** and put it on a RAW. Compare it with the `_edited` version. The two programs
   develop colours differently, so expect a similar look and not the same one.
6. **Move a photo to another folder.** The RAW, its JPEG and its `_edited.jpg` go together, and **Undo** brings
   them back.
7. **Export the photo** at the sizes you deliver, and look at the result where your clients will see it.

If a step does not work for the way you shoot, you have lost nothing: your library and your catalogue are as they
were.

## Move the rest

1. **Back up first:** the originals, and the Lightroom catalogue with its own backup command.
2. **Export the edited photos that matter** as `_edited` JPEG files, into the same folders as the originals. An
   unedited photo needs no export.
3. **If your originals are in Adobe's cloud, download them** and compare the number of files with the number
   Lightroom shows before you delete anything there.
4. **Add the top folder in Fotothiki.** It lists the subfolders by itself.
5. **Set up a [backup](guide/backup.md)** and test one restore.
6. **Keep Lightroom until you have finished a real job without it.** Check with Adobe what you can still open after a
   subscription ends before you cancel.

## When to stay with Lightroom

Fotothiki has fewer editing tools. It has no masks and no star rating. Sharpening is two sliders, without a radius, and
white balance is a shift, not a temperature in Kelvin. It has lens profiles for RAW only, and for fewer lenses: those
stored in Sony RAW files and those in the Lensfun database. If you need more than that on most photos, stay, or look at
the other programs in the
[comparison](https://fotothiki.com/docs/compare/).
