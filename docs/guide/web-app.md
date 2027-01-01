# Web app

The web app opens your library in a browser on a computer, iPad, iPhone or Android device. It is optional, and you run it on a server of your own. It includes folder, People and Tags browsing, Light and Crop adjustments, export and publishing shared galleries. Originals stay unchanged; saved adjustments and tags are shared through storage sync.

The private app is for the library owner. A [shared gallery](share.md) is a separate collection of published JPEG copies: anyone with its link can view and download them without signing in to your private library.

## Before you start

- Your library is already on storage with [Storage sync](storage-sync.md), and a computer that has the originals has finished its sync. That sync makes the copies the web app shows.
- You, or someone who looks after your server, can run a Docker container behind HTTPS. The [set-up notes](../../web-app/OPERATIONS.md) cover the owner's password, the authenticator code, access to the storage and backups.
- Cloudflare Access, or other protection of the same kind, stands in front of the app. The app is for one owner, not for a team.

## Sign in and out

Open the private address of your web app and complete any access check. Enter your Fotothiki password and, if enabled, the current code from your authenticator app.

Open **Account** to choose **Sign out on this device** or **Sign out of Fotothiki everywhere**. The second option ends Fotothiki browser sessions on your other devices too. If a separate access service protects the app, use the additional combined sign-out option on a shared device. Signing out everywhere does not disconnect desktop sharing credentials or revoke published galleries.

![The sign-in page on a phone](../images/guide/web-01-signin.jpg)

## Browse folders and photos

Choose **Folders**, then open a folder. On larger screens the navigation stays on the left; on a phone, scroll the navigation tabs horizontally if necessary. Use **Back** to go up a folder.

**Tiles** and **List** switch how folders are shown: as cards, or one per row with the number of photos at the right. Each browser remembers your choice. Photos always appear as thumbnails. The release number is beside the logo.

**Search by name** filters the current listing. Toggle **Name ↑** and **Date ↓** to change the sort order, and use **Load more** for further photos. **Refresh** reads changes from storage; allow a desktop sync to finish uploading before expecting new photos or edits.

Tap a thumbnail to open a photo. Use **Prev** and **Next**, swipe left or right on an unzoomed photo, or use the keyboard arrow keys. Tap **Zoom** or the image to toggle zoom; **Close** returns to the grid.

If a preview is missing, sync on a desktop with the original, then refresh. A **Conflict** entry needs attention before that photo can be used normally.

![Folders as tiles](../images/guide/web-02-folders.jpg)

![Folders as a list](../images/guide/web-03-list.jpg)

![The photos of a folder](../images/guide/web-04-photos.jpg)

![One photo, with Zoom, Tags, Edit, Export and Share](../images/guide/web-05-photo.jpg)

On a phone:

| List | Photos | Light |
|---|---|---|
| ![Folders as a list on a phone](../images/guide/web-08-phone-list.jpg) | ![A folder's photos on a phone](../images/guide/web-09-phone-photos.jpg) | ![Light on a phone](../images/guide/web-10-phone-edit.jpg) |

## People and Tags

Choose **People** and open a name to see photos already associated with that person. This browsing view does not provide face naming controls.

Choose **Tags** and open a tag to see its photos. To change one photo's tags, open it and choose **Tags**. Tap an existing tag to mark it for removal, enter a **New tag** if needed, then choose **Save tags**. **Cancel** returns without saving.

## Light and Crop

Open a photo and choose **Edit**. Under **Light**, adjust **Exposure**, **Contrast**, **Highlights**, **Shadows**, **Whites** and **Blacks**. **Auto** proposes light adjustments; **Reset Light** clears them. Under **White balance**, **Temperature** and **Tint** shift the colours, and **As shot** puts both back to 0. **Before** and **After** let you compare the result.

For **Crop**, use **Straighten**, the 90° rotation buttons and **Crop shape**. Choose what dragging should do in **Drag preview to**: move the crop, resize a corner, or adjust its width or height. Then drag on the preview. **Reset crop** restores the original crop.

Choose **Save** to publish your adjustments through sync, or **Cancel** to leave without saving. A RAW image may use a preview for editing; if unavailable, the app may offer to try the original on the server.

If you see **Photo changed**, refresh and review the current photo before trying again. In **Account → Pending changes**, retry an interrupted save. **Discard local change** removes pending local work; it does not undo changes already published to storage. If a pending save stays unresolved, look at the server's log.

![Light and Crop beside the photo, after Auto](../images/guide/web-06-edit.jpg)

## Export a copy

Open a photo and choose **Export**. Pick **Full size** or a size preset, and **JPEG** or **WebP**. For fixed shapes, choose **Crop to fill** or **Black border**, then **Download**. Export creates a rendered copy with your adjustments; it does not replace the original. Your browser controls where the download is saved.

![The Export choices](../images/guide/web-07-export.jpg)

## Publish and manage shared galleries

Use **Share** on one photo, or **Select** in the grid, tap the photos and choose **Share N**. Inside a folder or tag, **Share entire folder** or **Share entire tag** includes all matching photos, regardless of the name filter. A whole folder includes its subfolders.

In **Publish gallery**, set the **Public title**, **Days before expiry** and **Download size** (**Large** or **Full resolution**). Review the selection, then choose **Publish**. Anyone with the resulting link can view and download the JPEG copies.

Open **Shared** to follow publication progress. Review skipped photos and failed jobs; use **Retry** when appropriate. If photos changed since publication began, review the confirmation before reusing the accepted edits. If acceptance is uncertain, check **Shared** before submitting again.

For a published gallery, use **Copy link**, **Extend 30 days** or **Revoke**. **Cancel publication** stops a job; **Revoke all** covers listed jobs and links. Confirm revocation and check the refreshed list for failures or pending cancellations. Revocation removes published copies while preserving your library, but cannot recall files someone already downloaded.

## Share from the desktop: This computer or Web server

The desktop **Share** dialog keeps **This computer** as the default: this computer prepares and uploads the gallery. Use this route when adding photos to an existing gallery too.

This is optional: you can always share from the web app itself. With a web server connection configured, choose **Web server** for a new gallery to hand publication to the server. First set up **Share → Web settings**, including the matching local library root. Sync first, submit the gallery, and wait for acceptance before shutting down the computer. If the versions differ, sync and retry. If acceptance is unclear, check **Shared** in the web app before sending again. Very large selections may need splitting or the **This computer** route.

## Add to the Home Screen

On an iPhone or iPad:

1. Open the private app in **Safari**.
2. Open **Share**, then **Add to Home Screen**. Depending on your system version, first open **More** or **View More**. If the action is missing, look in **Edit Actions**.
3. Enable **Open as Web App** if offered, choose a name and tap **Add**.
4. Open the new icon and sign in if prompted.

On Android, with Chrome:

1. Open the private app and sign in.
2. Open the **⋮** menu and tap **Add to Home screen**, then **Install** if Chrome offers it.
3. Open the new icon and sign in if prompted.

The icon opens the web app; it still needs a network connection and valid sign-in. These Safari steps follow Apple's [iPhone guide](https://support.apple.com/guide/iphone/iphea86e5236/ios) and [iPad guide](https://support.apple.com/guide/ipad/ipad8f1f7a29/ipados).
