# Keeping a phone library after uninstall

Reviewed 2026-12-13 for target SDK 36. This is a design comparison. **Decided by the owner on 2026-12-14:**
the shared folder `Pictures/Fotothiki` with All files access, knowing that Google Play may refuse it
(built 2026-12-14, see `README.md`). The comparison below is kept for the record.

## Recommendation

For a Play build, keep the Python working tree private and offer a **user-chosen local folder**
through the Storage Access Framework (SAF) for a recoverable copy of the complete library. Start
with explicit backup and restore, then consider updating the copy after each import or edit.
An exported JPEG alone cannot recover the original, edit settings and tags.

Publish a new version only after reading back and verifying the original bytes and sidecars.
Keep the last verified version during interruptions. Record held files and their dates separately
so a restore cannot silently bring back a deletion. Show what is still only in the app, and
report missing access, a full disk or a disconnected card. Ask the owner to select the folder
again after reinstall. Never interpret a missing tree as an empty library.

This costs roughly another library's worth of space, plus temporary room for verification,
and extra I/O. It avoids changing the desktop code or giving the app access to unrelated files.
For a single durable copy, a larger project would have to make Android's document provider the
source of truth and stage files for Python. The unchanged holding code cannot operate directly
on that tree. Verify the provider's create, rename, delete and recovery behaviour before relying
on it. A cloud provider may use a network, so choose a local destination for offline use.

## Why a folder picker alone is insufficient

The core expects real paths. It opens originals with Pillow or LibRaw, scans subdirectories,
creates a hidden `.fotothiki` directory, writes a temporary file beside each settings file and
replaces it atomically. Holding and restore check links, walk trees and rename files on the
same filesystem. A URI or file descriptor for one image cannot supply its sibling files.
The current importer also renames from the private cache. Changing volumes would require
staging on the destination volume and checking a complete copy before publishing it.

| Location | After removal | Compatibility and cost |
|---|---|---|
| Internal files or app-specific external files | Removed | Direct paths work with the unchanged core. External storage can be unavailable. No broad permission. [App-specific storage](https://developer.android.com/training/data-storage/app-specific) |
| App directory returned by `getExternalMediaDirs()` under `Android/media` | Android documents deletion on uninstall | Real paths and media scanning, with less privacy. Deprecated since API 30. Shared visibility gives no retention guarantee. [Context API](https://developer.android.com/reference/android/content/Context#getExternalMediaDirs()) |
| Ordinary shared folder such as `Pictures/Fotothiki`, with all-files access | Files survive. Access must be granted again. | Closest to a direct path for unchanged Python on Android 11–16. Requires a special Settings grant that can be revoked, exposes unrelated files and needs filesystem and conflict tests. A user-selected path in the UI does not narrow the permission. [Android access rules](https://developer.android.com/training/data-storage/manage-all-files) |
| Shared media collection through MediaStore | Public media survives. A reinstall loses automatic ownership. | Good for JPEG export and public originals. Other apps can see them. Access to an image gives no general right to manage hidden JSON, temporary files and holding trees. Reacquire access after reinstall. [MediaStore and attribution](https://developer.android.com/training/data-storage/shared/media) |
| Ordinary user-selected SAF folder | Documents survive. Reconnect after reinstall. | No broad permission. Persist the tree grant across restarts. Provider operations use URIs, can be slow and need a copy adapter or working tree. [Document trees](https://developer.android.com/training/data-storage/shared/documents-files) |

## Version and distribution limits

- Android 10, the minimum, already offers SAF and MediaStore. The Android 11 all-files special
  access is unavailable there. A legacy storage opt-out cannot be a common solution.
- Android 11–12 enforce scoped storage here. [Direct paths for accessible media](https://developer.android.com/about/versions/11/privacy/storage)
  do not grant directory-wide writes. SAF cannot grant the internal volume root, reliable SD roots,
  the Download root, or Android/data and Android/obb trees. Choose a regular subfolder.
- Android 13 separates [media permissions by type](https://developer.android.com/about/versions/13/behavior-changes-13#granular-media-permissions).
  Android 14–16 allow [selected photo access](https://developer.android.com/about/versions/14/changes/partial-photo-video-access).
  Neither gives arbitrary JSON or directory access. Keep using the system picker for imports.
- [Google Play's all-files policy](https://support.google.com/googleplay/android-developer/answer/10467955?hl=en)
  requires declaration and approval for eligible core functions. Media access and manual selection
  do not qualify on their own. A photo editor with a chosen folder should not count on an exception.
  A separately distributed build avoids Play review but still needs the Android grant and explicit
  protection against external changes. [Play photo and video policy](https://support.google.com/googleplay/android-developer/answer/14115180?hl=en)
  also restricts broad media reads.

These conclusions use platform contracts and code inspection. No migration, uninstall experiment
on different vendors, or Play review has been performed.
