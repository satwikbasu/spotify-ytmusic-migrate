# Real, current stable builds of Chrome, Edge and Brave from their vendors'
# own apt repositories, plus Xvfb so the whole browser window (toolbar,
# extension menu) can be grabbed, not just the page.
#
#   docker build -t ferry-guide-capture docs/guide-capture
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive LANG=en_US.UTF-8 LANGUAGE=en_US:en LC_ALL=en_US.UTF-8 TZ=UTC

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg locales libatomic1 xvfb xdotool x11-utils imagemagick ffmpeg \
        fonts-noto-core fonts-noto-ui-core fonts-liberation2 fonts-dejavu-core \
    && sed -i 's/# en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen && locale-gen \
    && install -d -m 0755 /etc/apt/keyrings \
    && curl -fsSL https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor -o /etc/apt/keyrings/google.gpg \
    && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/google.gpg] https://dl.google.com/linux/chrome/deb/ stable main" > /etc/apt/sources.list.d/google-chrome.list \
    && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /etc/apt/keyrings/microsoft.gpg \
    && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/edge stable main" > /etc/apt/sources.list.d/microsoft-edge.list \
    && curl -fsSLo /etc/apt/keyrings/brave.gpg https://brave-browser-apt-release.s3.brave.com/brave-browser-archive-keyring.gpg \
    && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/brave.gpg] https://brave-browser-apt-release.s3.brave.com/ stable main" > /etc/apt/sources.list.d/brave-browser-release.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        google-chrome-stable microsoft-edge-stable brave-browser \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir playwright==1.65.3 pillow pyyaml

WORKDIR /work
