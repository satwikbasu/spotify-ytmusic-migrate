<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/mark-on-dark.svg">
    <img src="assets/brand/mark-on-light.svg" alt="Ferry" width="96" height="96">
  </picture>
</p>

<h1 align="center">Ferry</h1>

<p align="center">Move your Spotify playlists to YouTube Music.</p>

Ferry copies your Spotify playlists, private ones and Liked Songs included, into YouTube Music.
It runs on your own computer, works quietly in the background (big libraries take hours), and picks
up where it left off if it is interrupted. Free and open source.

<p align="center">
  <img src="https://satwikbasu.github.io/ferry/assets/guide/app-hero.png" alt="The Ferry window with a Spotify card and a YouTube Music card" width="720">
</p>

## Download

- **Windows 10 or 11 (64-bit):** download `Ferry-Setup-0.9.0-x64.exe` from the
  [latest release](https://github.com/satwikbasu/ferry/releases/latest).
  [Install guide](https://satwikbasu.github.io/ferry/install-windows.html)
- **Linux:** open a Terminal and run
  ```sh
  curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh
  ```
  [Install guide](https://satwikbasu.github.io/ferry/install-linux.html)
- **Mac:** not yet.

## How it works

1. Ferry reads your playlists with your own free Spotify developer app.
2. A small browser helper, Ferry Connector, hands Ferry your YouTube Music sign-in.
3. Ferry finds each song on YouTube Music and adds it to a matching playlist.

## Guide

The [step-by-step guide](https://satwikbasu.github.io/ferry/) has pictures for every step:
[install](https://satwikbasu.github.io/ferry/install-windows.html),
[add the browser helper](https://satwikbasu.github.io/ferry/connect-browser.html),
[connect Spotify](https://satwikbasu.github.io/ferry/connect-spotify.html),
[move your music](https://satwikbasu.github.io/ferry/using-ferry.html) and
[questions](https://satwikbasu.github.io/ferry/faq.html).

## Privacy

Everything stays on your computer. Ferry talks only to Spotify and YouTube Music, and there is no
Ferry server. Saved logins are encrypted. Read the [privacy policy](https://satwikbasu.github.io/ferry/privacy.html).

## Disclaimer

Ferry is not affiliated with, or endorsed by, Spotify or YouTube. It uses YouTube Music's unofficial
web interface through [ytmusicapi](https://github.com/sigma67/ytmusicapi), which may change or stop
working at any time. Use it at your own risk.

## Building from source

See [docs/BUILDING.md](docs/BUILDING.md).

## License

[MIT](LICENSE)

## Contact

Open an [issue](https://github.com/satwikbasu/ferry/issues) or write to satwikbasu001@gmail.com.
