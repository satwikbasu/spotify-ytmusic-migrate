# Shots that must be taken by hand

Some guide pictures can only be taken on a real Windows PC or on a signed-in
Spotify developer account. This is the exact list. Everything else is made by
the scripts in this folder (see README.md).

Save every file into `docs/site/assets/guide/` with the exact name given; the
site already points at these names (until then it shows a placeholder card).
After saving, run `python docs/guide-capture/annotate_manual.py` to add the
rings and numbers listed below (or add them by hand in the same style:
`#D9462A` ring, 3 px at 1x, rounded corners, white-edged numbered circle).

## Before you start

- **Windows 11**, display language **English (United States)**, **Light** mode
  (Settings > Personalization > Colors > Choose your mode: Light), default
  accent colour, no desktop clutter in frame.
- Display scale **150%** or **200%** (Settings > System > Display > Scale) so
  pictures are sharp on phones. Note the scale in the commit message.
- Use a **fresh Windows user account** named `Alex` (or anything generic), so
  no real name, email or picture appears anywhere: Start menu, title bars,
  taskbar, Explorer paths (`C:\Users\Alex\...`).
- Browsers: fresh profile, signed out of the browser itself, no bookmarks bar,
  no other extensions. Window size **1280 x 800** (any window-sizing tool, or
  `Win + Left` then drag; exact pixels matter less than consistency).
- Take window pictures with **Snipping Tool > Window mode** (`Win + Shift + S`,
  choose Window), so there is no wallpaper around them. Save as PNG.
- Clips: **Snipping Tool > Record** (`Win + Shift + R`), select just the area
  listed, 5 to 15 seconds, no sound. Save the MP4 into
  `docs/guide-capture/raw/` and run `docs/guide-capture/encode_clip.sh raw.mp4
  NAME` to make the small `.webm`, `.mp4` and `.poster.jpg` for the site.
- **Never** show a real Client ID, Client Secret, email address, account name,
  profile picture, or playlist name that is personal. Blur these with a strong
  Gaussian blur (radius 12 px or more) or cover with a solid block. Blurring is
  done before the file is committed. Check every picture at 100% zoom before
  committing.

## Windows: download and install

| File | What to show | Window / area | Mark | Blur |
|---|---|---|---|---|
| `win-01-download.png` | Edge or Chrome with the download finished: the downloads panel showing `Ferry-Setup-0.9.0-x64.exe` and its **Open file** link. Downloaded from the real GitHub release page. | Browser window 1280 x 800, crop to the top 1280 x 500 | Ring 1 on **Open file** | Any other downloads in the list |
| `win-02-smartscreen.png` (spare; the page uses the clip) | The blue **Windows protected your PC** dialog right after opening the installer. | The dialog only (Window mode) | Ring 1 on **More info** | Nothing (it shows no personal data) |
| `win-03-run-anyway.png` | Same dialog after clicking More info: App, Publisher: Unknown publisher, and the **Run anyway** button. | The dialog only | Ring 2 on **Run anyway** | Nothing |
| `win-smartscreen` (clip) | Double-click the installer in the downloads panel, the dialog appears, click **More info**, click **Run anyway**, installer opens. 8 to 12 s. | The area around the dialog, about 900 x 700 | None (the pointer shows it) | Nothing |
| `win-04-installer-welcome.png` | First page of the Ferry installer. | Installer window | Ring on the **Next** (or **Install**) button | Nothing |
| `win-05-installer-finish.png` | Last page, with **Launch Ferry** ticked. | Installer window | Ring on **Finish** | Nothing |
| `win-06-start-menu.png` | Start menu opened, `Ferry` typed in search, Ferry as the best match with its icon. | Start menu only | Ring on the Ferry result | The user name and picture at the bottom left of Start (or crop them out) |
| `win-08-tray.png` | Taskbar corner with the hidden-icons arrow open, showing the Ferry tray icon while a migration runs (the dot on the icon). Hover it so the tooltip shows. | Crop to about 500 x 300 around the tray | Ring on the Ferry icon | Other tray apps if they reveal anything personal |
| `win-09-uninstall.png` | Settings > Apps > Installed apps, search `Ferry`, the **...** menu open with **Uninstall**. | Settings window 1280 x 800 | Ring on **Uninstall** | The user name and picture in the Settings sidebar |

## Windows: adding the extension (the folder picker)

The browser side of this step is captured automatically in Chrome, Edge and
Brave. Only the Windows folder picker has to be shot by hand.

| File | What to show | Window / area | Mark | Blur |
|---|---|---|---|---|
| `win-07-folder-picker-paste.png` | In Chrome, click **Load unpacked**. In the **Select the extension directory** window, click the address bar at the top, press `Ctrl + V` to paste the path Ferry copied (`%LOCALAPPDATA%\Programs\Ferry\extension`), press Enter, so the folder's contents show. | The folder picker window only | Ring 1 on the address bar, ring 2 on **Select Folder** | The user name if a full `C:\Users\<name>` path is visible |
| `win-folder-picker` (clip, optional) | The same, from clicking the address bar to clicking **Select Folder** and the Ferry Connector card appearing. 10 to 15 s. | Browser window 1280 x 800 | None | As above |

Also check (no picture needed): when Chrome starts the next time, does it show
any message about developer mode extensions? Write down the exact wording and
buttons in the pull request, so the FAQ can quote it.

## Spotify developer dashboard

Use a Spotify account made for testing, never the owner's personal account,
and delete the test app afterwards. Browser: Chrome, fresh profile, 1280 x 800,
English. Crop out the account avatar and name at the top right, or blur them.

| File | What to show | Window / area | Mark | Blur |
|---|---|---|---|---|
| `spotify-01-create-form.png` | `developer.spotify.com/dashboard/create`, form filled: App name `Ferry`, App description `Moves my playlists`, Redirect URI `http://127.0.0.1:29317/callback` already added (shown in the list under the box), **Web API** ticked, terms ticked, **Save** visible. Zoom the browser out (80%) if the whole form does not fit. | Browser 1280 x 800, crop away the empty sides | Small rings: 1 App name, 2 Redirect URIs list, 3 Web API, 4 Save | Avatar / account name |
| `spotify-02-redirect-add.png` | Close-up of the Redirect URIs box with the address pasted in, before clicking **Add**. | Crop to about 900 x 260 around the field | Ring on **Add** | Nothing |
| `spotify-03-settings.png` | The new app's page (after Save) with the **Settings** button. | Browser 1280 x 800 | Ring on **Settings** | Avatar / account name, the app's ID if it shows in the URL (blur the address bar part after `/dashboard/`) |
| `spotify-04-client-id.png` | Settings > Basic Information with the **Client ID** row and its copy button. Do **not** click "View client secret". | Crop to about 1000 x 360 around the Client ID row | Ring on the Client ID value and copy button | **The Client ID value: blur all of it**, and the address bar app ID |
| `spotify-create-app` (clip) | From the empty create form to clicking **Save**: type the name and description, paste the Redirect URI, click **Add**, tick **Web API**, tick terms, click **Save**. 12 to 15 s; speed up 1.5x if needed (`encode_clip.sh --speed 1.5`). | Browser 1280 x 800 | None | Avatar, and blur the Client ID on the final frame if it appears |

After the shots: delete the test app on the dashboard (Settings > Delete).

## Linux

Wait until `install.sh` is live at `https://satwikbasu.github.io/ferry/install.sh`.
Use a fresh Ubuntu 24.04 desktop (a virtual machine is fine), user `alex`,
light theme, GNOME Terminal at 100 x 28 characters, default font.

| File | What to show | Window / area | Mark | Blur |
|---|---|---|---|---|
| `linux-01-terminal.png` | Terminal with the install command pasted and its output finished (the line that says Ferry is installed). | Terminal window only | Ring on the command | The host name in the prompt if it is not generic |
| `linux-install` (clip) | Open Terminal with `Ctrl + Alt + T`, paste the command, press Enter, the install finishes, then Ferry opens from the app menu. 10 to 15 s; speed up the download part (`encode_clip.sh --speed 2`). | Whole screen, 1280 x 800 | None | As above |

## The app during a real migration

This one needs a real run, so they are taken by hand from the app (Windows,
light mode, window at its default size). Use a test Spotify account whose
playlists have made-up names, or blur every playlist and song name.

| File | What to show | Mark | Blur |
|---|---|---|---|
| `app-09-moving.png` | "Moving your music", partway through, with the progress bar and time left. | None | Playlist and song names unless made up |

## Checklist before committing

- [ ] Every file is in `docs/site/assets/guide/` with the exact name above.
- [ ] Viewed at 100%: no real names, emails, avatars, Client IDs or secrets.
- [ ] Light mode, English, no notifications or unrelated windows in frame.
- [ ] Each clip is under about 1 MB (`ls -lh docs/site/assets/guide/*.webm`).
