# Backup

[User guide](README.md) › Backup

Backup keeps an encrypted copy of the folders you choose on storage of your own that you reach over SFTP.
It is encrypted on this computer before anything is sent. It needs [restic](https://restic.net) and
OpenSSH (on Windows, restic comes with the installer and OpenSSH is part of Windows); what you need and what has been tested is in [Backup and Sync](../backup-and-sync.md).

[Storage sync](storage-sync.md) passes deletions on to every computer, so keep a separate backup.

## Set it up (once)

### 1. Open the Backup page

Press the **Backup** button on the left rail (the cloud). Press **Connect…**.

![The Backup page before it is connected](../images/guide/backup-01-page.jpg)

### 2. Enter your storage

Enter the server, your user name and your password. The password is used once, to install this computer's
own key on the server; it is not saved.

![Connect backup storage](../images/guide/backup-02-connect.jpg)

### 3. Choose a backup password

The first time, choose a backup password and type it twice. **Keep a copy somewhere safe:** without it
the backup cannot be read, and every computer that uses this backup needs it.

![Choose a backup password](../images/guide/backup-03-password.jpg)

### 4. Choose the folders

Right-click a folder on the left and choose **Include in backup**. Use **Exclude from backup** on a folder
inside it to leave that one out. Included folders get a small mark in the list.

![Include in backup in a folder's menu](../images/guide/backup-04-include.jpg)

## Back up

Press **Back up now**. The progress shows the folder, the files and the time left. Cancel is safe: the
next backup continues from there.

![A backup running](../images/guide/backup-05-running.jpg)

When it is done, the page shows the included folders and the **History** of backups. Only what changed is
sent each time, so later backups are quick.

![The Backup page after a backup, with its history](../images/guide/backup-06-done.jpg)

## Restore

Press **Restore…** next to a backup in the History. Choose the folders to restore and where to put them.
Restored photos always go into a new or empty folder; your own photo folders are never written to.

![The Restore dialog](../images/guide/backup-07-restore.jpg)

Next: [Sync](sync.md).
