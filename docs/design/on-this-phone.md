# Phone gallery (2026-12-25)

The approved implementation supersedes the December 21 sketch below. See [issue #28](https://github.com/sasmargianakis/fotothiki/issues/28)
and the [Phone guide](../guide/phone.md#phone-gallery). Only Camera starts enabled. Historical receipts and duplicates
have a separate badge. Only a fresh read-back during the current review counts toward the space estimate.
Delete from phone removes selected local files with one system confirmation on Android 11 and newer. It leaves library copies intact.

## Original proposal (historical)

## Goal

The owner takes photos on the phone, gets them onto the storage quickly, then deletes them from the phone
by hand in the Photos app after some days to save space. Fotothiki has to show what the phone has, send
what is missing, and make it obvious which photos are safe to delete in the Photos app.

## Decisions

- **Fotothiki never deletes from the phone** (owner, 2026-12-21). Removing photos from the phone stays a
  manual step in the Photos app. The guide's promise "never deletes or changes anything in the phone's
  gallery" stays true.
- **One way only.** Photos go from the phone to the library. Deleting a photo from the phone never deletes
  it from the library, and it is not uploaded again.

## What it adds

A fourth tab in **Your albums**: **On this phone**, next to Folders, Tags and People.

- **Shows what the Photos app shows**: every gallery folder Android lists (Camera, Screenshots, WhatsApp,
  Downloads, …), newest first, grouped by day. Folders can be switched off in the settings. Camera is on;
  the others start on too, and the owner can turn off any of them.
- **A badge on each photo**:
  - ✓ on the storage, verified (read back and found identical, SHA-256), or already in the library as a
    duplicate.
  - • on the phone only.
  - ! can't be uploaded (for example HEIC), with the reason when tapped.
- **Upload N new** sends every • photo, as Camera uploads does today, into `Mobile/dd-mm-YYYY`. The same
  settings apply (Wi-Fi only, charging only, RAW, videos), and the automatic scan covers the chosen folders.
- **Safe to delete line** at the top, for the manual clean-up in the Photos app: for example
  *Everything up to 14 Dec is on the storage*, or *3 photos from 12 Dec aren't uploaded yet*, tapping to
  show them. A day header also carries ✓ when every photo of that day is on the storage.
- Tapping a photo opens it from the phone's file (no download). Share and Export work as for library photos.

## What changes in the code

- The scan reads MediaStore for the chosen buckets, not only `DCIM/Camera/%` (`CameraUploads.kt`).
- The upload records (already kept, and not cleared with the cache) give each photo's badge without reading
  it again; a photo not in the records shows • until a scan checks it.
- Camera uploads stays where it is in **Storage**, for its settings and last result.

## Mockup

`mockups/mobile-on-this-phone.html`. As drawn, pending the owner's go-ahead: the tab is labelled **Phone** to
fit four tabs; switched-off folders stay listed, greyed; the tab shows the whole gallery, and the line at the top
answers the safety question; Storage → Camera uploads becomes **Phone folders**.
