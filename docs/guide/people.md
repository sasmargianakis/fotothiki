# People

[User guide](README.md) › People

Name a face once and Fotothiki suggests the same person in your other photos. Faces are found and compared
on this computer; no photo is sent anywhere. See [Data and privacy](../data-and-privacy.md).

The AppImage, the macOS app and the Windows installer carry the two small face models. With a pip install, run `fotothiki --fetch-models` once
first; see [Install](../install.md#face-models-people).

## Name a face, step by step

### 1. Open the People tool

Open a photo and press the **People** button on the right rail (the person icon). Each face gets a frame.
The panel lists the faces; once some people are named, it says who an unnamed face looks like.

![The People tool: the face is framed and "looks like Alex"](../images/guide/people-01-tool.jpg)

If the suggestion is right, press **Yes**. That's all.

### 2. Or click the frame and type a name

Click the frame. A box opens: start typing and pick the person from the list, or choose *New person* to
add a name you have not used before.

![Naming a face: the list offers Alex](../images/guide/people-02-name.jpg)

**Mark a face it missed** lets you draw a frame by hand. The **×** next to a face takes its name off, or
hides a frame that is not a face or is someone you do not want to name.

## See a person's photos

Open the **People** tab on the left. Each person is listed with two numbers: the photos you confirmed, and
the probable ones still to check. Click a person:

- **In this folder** or **Whole library** chooses where to look.
- **All** shows confirmed and probable photos; **To check** shows only the probable ones.
- On a probable photo, **✓** confirms it is that person and **✗** says it is not.

![A person's photos, with probable ones to confirm](../images/guide/people-03-person.jpg)

You can move, export, share or delete these photos just as in a folder. Right-click a person in the list to
**Rename…** them or **Remove this name…** from every photo.

The names reach your other devices with the photos. The **People** tab of the
[Android app](phone.md#tags-and-people) lists the people named or confirmed here, with their photos; faces
are found and named only on a computer.

## Look at the whole library

To find people in photos you have not opened, press **Start** at the bottom of the People tab. Fotothiki
looks at each photo once, in the background, and you can keep working. You can pause it at any time.

Next: [Export](export.md).
