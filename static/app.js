(() => {
  "use strict";

  const form = document.querySelector("#lookup");
  const urlInput = document.querySelector("#url");
  const submitButton = document.querySelector("#look-up");
  const statusNode = document.querySelector("#status");
  const result = document.querySelector("#result");
  const jobNode = document.querySelector("#job");
  const meter = document.querySelector("#meter");
  const engines = document.querySelector("#engines");
  const ffmpegNote = document.querySelector("#ffmpeg-note");
  const app = document.querySelector("#app");
  const buttonPayloads = new WeakMap();

  let currentManifest = null;
  let lookupBusy = false;
  let downloadBusy = false;
  let ffmpegMissing = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null && text !== "") node.textContent = String(text);
    return node;
  }

  function asText(value) {
    return typeof value === "string" ? value.trim() : "";
  }

function list(value) {
  return Array.isArray(value) ? value.filter((item) => item != null && item !== "") : [];
}

  function articleFor(word) {
    return /^[aeiou]/i.test(word) ? "an" : "a";
  }

  function requestInit(method, body, timeoutMs) {
    const headers = { Accept: "application/json" };
    const init = { method, cache: "no-store", headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
      init.signal = AbortSignal.timeout(timeoutMs);
    }
    return init;
  }

  async function readBody(response) {
    const text = await response.text();
    const trimmed = text.trim();
    if (!trimmed || trimmed.startsWith("<")) return null;
    try {
      return JSON.parse(trimmed);
    } catch {
      return { detail: trimmed.replace(/\s+/g, " ").slice(0, 280) };
    }
  }

  function formatProblem(body, fallback) {
    if (!body) return fallback;
    if (typeof body === "string" && body.trim()) return body.trim().slice(0, 500);
    if (typeof body.error === "string" && body.error.trim()) return body.error.trim();
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail.trim();
    if (Array.isArray(body.detail)) {
      const text = body.detail
        .map((item) => {
          if (typeof item === "string") return item;
          if (item && typeof item.msg === "string") return item.msg;
          return "";
        })
        .filter(Boolean)
        .join(" ");
      if (text) return text;
    }
    if (body.detail && typeof body.detail === "object") {
      const nested = asText(body.detail.message) || asText(body.detail.msg);
      if (nested) return nested;
    }
    if (typeof body.message === "string" && body.message.trim()) return body.message.trim();
    return fallback;
  }

  function isTimeout(error) {
    return Boolean(error) && (error.name === "TimeoutError" || error.name === "AbortError");
  }

  function sleep(ms) {
    return new Promise((resolve) => {
      window.setTimeout(resolve, ms);
    });
  }

  function setStatus(message, isError) {
    statusNode.textContent = message;
    statusNode.classList.toggle("is-error", Boolean(isError));
  }

  function setJob(message, isError) {
    jobNode.textContent = message;
    jobNode.classList.toggle("is-error", Boolean(isError));
  }

  function setMeter(percent) {
    if (percent == null) {
      meter.hidden = true;
      meter.removeAttribute("value");
      return;
    }
    meter.hidden = false;
    meter.value = percent;
  }

  function setMeterIndeterminate() {
    meter.hidden = false;
    meter.removeAttribute("value");
  }

  function progressPercent(progress) {
    let value = progress;
    let asPercent = false;
    if (typeof value === "string") {
      const trimmed = value.trim();
      if (!trimmed) return null;
      asPercent = trimmed.endsWith("%");
      value = Number(trimmed.replace(/%$/, ""));
    }
    if (typeof value !== "number" || Number.isNaN(value)) return null;
    const percent = !asPercent && value <= 1 ? value * 100 : value;
    return Math.max(0, Math.min(100, Math.round(percent)));
  }

  function safePath(value) {
    if (typeof value !== "string") return null;
    const trimmed = value.trim();
    if (!trimmed || /[\s\\]/.test(trimmed)) return null;
    if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return trimmed;
    try {
      const url = new URL(trimmed, window.location.origin);
      if (url.origin === window.location.origin) return `${url.pathname}${url.search}`;
    } catch {
      return null;
    }
    return null;
  }

  function parsePublicUrl(raw) {
    let url;
    try {
      url = new URL(raw.trim());
    } catch {
      return "";
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") return "";
    if (url.username || url.password) return "";
    return url.toString();
  }

  function formatDuration(seconds) {
    const total = Math.round(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    const clock = `${minutes}:${String(secs).padStart(2, "0")}`;
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}` : clock;
  }

  function durationStamp(seconds) {
    const total = Math.round(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    let stamp = "PT";
    if (hours) stamp += `${hours}H`;
    if (hours || minutes) stamp += `${minutes}M`;
    stamp += `${secs}S`;
    return stamp;
  }

  function asSeconds(value) {
    if (typeof value === "number" && Number.isFinite(value) && value >= 0) return value;
    if (typeof value === "string" && value.trim() && Number.isFinite(Number(value)) && Number(value) >= 0) {
      return Number(value);
    }
    return null;
  }

  function heightLabel(height) {
    if (typeof height === "number" && Number.isFinite(height)) return `${height}p`;
    if (typeof height === "string" && /^\d+$/.test(height.trim())) return `${height.trim()}p`;
    return String(height);
  }

  function warningNote(value) {
    if (typeof value === "string" && value.trim()) return value.trim();
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return asText(value.message) || asText(value.msg);
    }
    return "";
  }

  function truncatedNote(value) {
    if (value === true) return "Only part of this post was returned.";
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number" && Number.isFinite(value) && value !== 0) {
      return "Only part of this post was returned.";
    }
    return "";
  }

  function foundMessage(manifest) {
    const title = asText(manifest.title);
    const platform = asText(manifest.platform_label) || asText(manifest.platform);
    const kind = asText(manifest.kind);
    const what = [platform, kind].filter(Boolean).join(" ");
    if (title && what) return `Found ${articleFor(what)} ${what}: ${title}.`;
    if (title) return `Found ${title}.`;
    if (what) return `Found ${articleFor(what)} ${what}.`;
    return "Found the post.";
  }

  function engineToken(label, data, key) {
    if (!Object.prototype.hasOwnProperty.call(data, key)) return "";
    const value = data[key];
    if (value === true) return label;
    if (typeof value === "string" && value.trim()) return `${label} ${value.trim()}`;
    if (typeof value === "number" && Number.isFinite(value)) return `${label} ${value}`;
    if (value === false || value == null) return `${label} unavailable`;
    return label;
  }

  function cookieToken(data) {
    if (!Object.prototype.hasOwnProperty.call(data, "cookies")) return "";
    const value = data.cookies;
    if (value === true) return "cookies";
    if (value === false || value == null) return "no cookies";
    if (typeof value === "string" && value.trim()) {
      return value.trim().length <= 24 ? `cookies ${value.trim()}` : "cookies file";
    }
    return "cookies";
  }

  function makeButton(text, ariaLabel, statusLabel, payload) {
    const button = el("button", "choice", text);
    button.type = "button";
    button.dataset.readyLabel = ariaLabel;
    button.dataset.statusLabel = statusLabel;
    button.setAttribute("aria-label", ariaLabel);
    buttonPayloads.set(button, payload);
    return button;
  }

  function applyBusy() {
    result.querySelectorAll("button").forEach((button) => {
      const payload = buttonPayloads.get(button);
      const blocked = Boolean(payload && payload.audio === "mp3" && ffmpegMissing);
      button.disabled = downloadBusy || blocked;
      if (blocked) {
        button.title = "Audio conversion needs ffmpeg.";
        button.setAttribute("aria-label", "MP3 needs ffmpeg");
        return;
      }
      button.removeAttribute("title");
      if (button.dataset.readyLabel) button.setAttribute("aria-label", button.dataset.readyLabel);
    });
  }

  function missingBox(index) {
    return el("div", "missing", index == null ? "–" : String(index));
  }

function finiteNumber(value) {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() && Number.isFinite(Number(value))) return Number(value);
  return null;
}

function imageCaption(image) {
  const parts = [];
  const width = finiteNumber(image.width);
  const height = finiteNumber(image.height);
  if (width != null && height != null) parts.push(`${width} × ${height}`);
    const ext = asText(image.ext).replace(/^\./, "");
    if (ext) parts.push(ext);
    return parts.join(" · ");
  }

  function renderSlide(image) {
    const item = el("li", "slide");
    const figure = el("figure");
    const src = safePath(image.preview);
    const alt = image.index == null ? "Image" : `Image ${image.index}`;
    if (!src) {
      figure.append(missingBox(image.index));
    } else {
      const img = el("img", "frame");
      img.alt = alt;
      img.draggable = false;
      img.addEventListener("error", () => {
        img.replaceWith(missingBox(image.index));
      });
      img.src = src;
      figure.append(img);
    }
    const caption = imageCaption(image);
    if (caption) figure.append(el("figcaption", null, caption));
    item.append(figure);
    if (image.index != null) {
      item.append(makeButton(
        "Download",
        `Download image ${image.index}`,
        `image ${image.index}`,
        { action: "file", index: image.index },
      ));
    }
    return item;
  }

  function renderClip(clip) {
    const item = el("li", "clip");
    const src = safePath(clip.preview);
    if (!src) {
      item.append(missingBox(clip.index));
    } else {
      const img = el("img", "frame");
      img.alt = "";
      img.draggable = false;
      img.addEventListener("error", () => {
        img.replaceWith(missingBox(clip.index));
      });
      img.src = src;
      item.append(img);
    }
    const body = el("div");
    const label = asText(clip.label) || (clip.index == null ? "Clip" : `Clip ${clip.index}`);
    body.append(el("p", "clip-label", label));
    const ext = asText(clip.ext).replace(/^\./, "");
    if (ext) body.append(el("p", "clip-meta", ext));
    if (clip.index != null) {
      const actions = el("div", "actions");
      actions.append(makeButton(
        "Best",
        `Download best quality of ${label}`,
        `best ${label}`,
        { action: "file", index: clip.index },
      ));
      list(clip.heights).forEach((height) => {
        const name = heightLabel(height);
        actions.append(makeButton(
          name,
          `Download ${name} of ${label}`,
          `${name} ${label}`,
          { action: "file", index: clip.index, height },
        ));
      });
      body.append(actions);
    }
    item.append(body);
    return item;
  }

  function addSection(parent, title) {
    const section = el("section");
    const heading = el("h3", null, title);
    heading.id = `kept-${title.toLowerCase()}`;
    section.setAttribute("aria-labelledby", heading.id);
    section.append(heading);
    parent.append(section);
    return section;
  }

  function renderManifest(manifest) {
    currentManifest = manifest;
    const article = el("article");
    const title = asText(manifest.title);
    const platform = asText(manifest.platform_label) || asText(manifest.platform);
    const kind = asText(manifest.kind);
    if (platform || kind) {
      const kicker = el("p", "kicker");
      if (platform) kicker.append(el("span", "badge", platform));
      if (kind) kicker.append(el("span", "kind", kind));
      article.append(kicker);
    }

    const heading = el("h2", null, title || "Untitled");
    heading.tabIndex = -1;
    article.append(heading);

    const author = asText(manifest.author);
    const seconds = asSeconds(manifest.duration_seconds);
    if (author || seconds != null) {
      const byline = el("p", "byline");
      if (author) byline.append(document.createTextNode(author));
      if (author && seconds != null) byline.append(document.createTextNode(" · "));
      if (seconds != null) {
        const time = el("time", null, formatDuration(seconds));
        time.dateTime = durationStamp(seconds);
        byline.append(time);
      }
      article.append(byline);
    }

    const cover = safePath(manifest.cover);
    if (cover) {
      const img = el("img", "cover");
      img.alt = title ? `Cover for ${title}` : "Cover";
      img.draggable = false;
      img.addEventListener("error", () => {
        img.remove();
      });
      img.src = cover;
      article.append(img);
    }

    const warning = warningNote(manifest.warning);
    const truncated = truncatedNote(manifest.truncated);
    const describedBy = [];
    if (warning) {
      const note = el("p", "notice", warning);
      note.id = "kept-warning";
      describedBy.push(note.id);
      article.append(note);
    }
    if (truncated) {
      const note = el("p", "notice", truncated);
      note.id = "kept-truncated";
      describedBy.push(note.id);
      article.append(note);
    }
    if (describedBy.length) heading.setAttribute("aria-describedby", describedBy.join(" "));

    const video = manifest.video || {};
    const audio = manifest.audio || {};
    const images = list(manifest.images);
    const clips = list(manifest.clips);

    if (video.available) {
      const section = addSection(article, "Video");
      const actions = el("div", "actions");
      actions.append(makeButton("Best", "Download best video", "best video", { action: "file" }));
      list(video.heights).forEach((height) => {
        const name = heightLabel(height);
        actions.append(makeButton(
          name,
          `Download ${name} video`,
          `${name} video`,
          { action: "file", height },
        ));
      });
      section.append(actions);
    }

    if (audio.available) {
      const section = addSection(article, "Audio");
      const actions = el("div", "actions");
      actions.append(
        makeButton("MP3", "Download MP3 audio", "MP3 audio", { action: "audio", audio: "mp3" }),
        makeButton("Original audio", "Download original audio", "original audio", { action: "audio", audio: "original" }),
      );
      section.append(actions);
    }

    if (images.length) {
      const section = addSection(article, "Images");
      const actions = el("div", "actions");
      actions.append(
        makeButton("All images (ZIP)", "Download all images as a ZIP", "all images", { action: "zip" }),
        makeButton("All slides as PDF", "Download all slides as a PDF", "all slides", { action: "pdf" }),
      );
      section.append(actions);
      const strip = el("ul", "filmstrip");
      images.forEach((image) => {
        strip.append(renderSlide(image));
      });
      strip.addEventListener("focusin", (event) => {
        const slide = event.target.closest(".slide");
        if (slide) slide.scrollIntoView({ inline: "nearest", block: "nearest" });
      });
      section.append(strip);
    }

    if (clips.length) {
      const section = addSection(article, "Clips");
      const strip = el("ul", "clips");
      clips.forEach((clip) => {
        strip.append(renderClip(clip));
      });
      section.append(strip);
    }

    if (!video.available && !audio.available && !images.length && !clips.length) {
      article.append(el("p", "notice", "Nothing on this post can be saved from here."));
    }

    result.replaceChildren(article);
    applyBusy();
    heading.focus();
  }

  function renderHealth(data) {
    ffmpegMissing = data.ffmpeg === false;
    const tokens = [
      engineToken("yt-dlp", data, "yt_dlp"),
      engineToken("gallery-dl", data, "gallery_dl"),
      data.ffmpeg === false ? "no ffmpeg" : engineToken("ffmpeg", data, "ffmpeg"),
      cookieToken(data),
    ].filter(Boolean);
    engines.textContent = tokens.join(" · ");
    ffmpegNote.hidden = data.ffmpeg !== false;
    applyBusy();
  }

  async function loadHealth() {
    try {
      const response = await fetch("/api/health", requestInit("GET", undefined, 10000));
      const body = await readBody(response);
      if (!response.ok || !body || typeof body !== "object") {
        engines.textContent = "Engine versions could not be read.";
        return;
      }
      renderHealth(body);
    } catch {
      engines.textContent = "Engine versions could not be read.";
    }
  }

  async function lookup(raw) {
    const parsed = parsePublicUrl(raw);
    if (!parsed) {
      urlInput.setAttribute("aria-invalid", "true");
      setStatus("Enter a public http or https link.", true);
      urlInput.focus();
      return;
    }

    lookupBusy = true;
    submitButton.disabled = true;
    submitButton.textContent = "Looking…";
    app.setAttribute("aria-busy", "true");
    setStatus("Looking up that link.", false);

    try {
      const response = await fetch("/api/inspect", requestInit("POST", { url: parsed }, 45000));
      const body = await readBody(response);
      if (!response.ok) {
        urlInput.setAttribute("aria-invalid", "true");
        setStatus(formatProblem(body, "That link could not be read."), true);
        return;
      }
      if (!body || typeof body !== "object" || body.id == null) {
        setStatus("The lookup did not return a manifest.", true);
        return;
      }
      urlInput.removeAttribute("aria-invalid");
      try {
        renderManifest(body);
      } catch (error) {
        console.error(error);
        setStatus("The result could not be shown.", true);
        return;
      }
      setStatus(foundMessage(body), false);
    } catch (error) {
      setStatus(isTimeout(error) ? "The lookup timed out." : "Could not reach Kept.", true);
    } finally {
      lookupBusy = false;
      submitButton.disabled = false;
      submitButton.textContent = "Look up";
      app.removeAttribute("aria-busy");
    }
  }

  function jobName(job, label) {
    return typeof job.filename === "string" && job.filename.trim() ? job.filename.trim() : label;
  }

  function jobError(job) {
    if (typeof job.error === "string" && job.error.trim()) return job.error.trim();
    return formatProblem(job, "The download failed.");
  }

  async function pollJob(jobId, label) {
    const started = Date.now();
    let failures = 0;
    const limit = 20 * 60 * 1000;

    while (Date.now() - started < limit) {
      let response;
      let body;
      try {
        response = await fetch(
          `/api/jobs/${encodeURIComponent(String(jobId))}`,
          requestInit("GET", undefined, 15000),
        );
        body = await readBody(response);
        failures = 0;
      } catch (error) {
        failures += 1;
        if (failures >= 4) {
          setMeter(null);
          setJob(isTimeout(error) ? "Checking the download timed out." : "Could not check the download.", true);
          return;
        }
        await sleep(800);
        continue;
      }

      if (!response.ok || !body || typeof body !== "object") {
        setMeter(null);
        setJob(formatProblem(body, "Could not check the download."), true);
        return;
      }

      const status = typeof body.status === "string" ? body.status.toLowerCase() : "";
      const name = jobName(body, label);
      const percent = progressPercent(body.progress);

      if (status === "queued") {
        setMeterIndeterminate();
        setJob(`Queued — ${name}.`, false);
      } else if (status === "running") {
        if (percent == null) setMeterIndeterminate();
        else setMeter(percent);
        setJob(percent == null ? `Saving ${name}…` : `Saving ${name}… ${percent}%.`, false);
      } else if (status === "done") {
        setMeter(100);
        setJob(`Starting ${name}.`, false);
        window.location.assign(`/api/jobs/${encodeURIComponent(String(jobId))}/file`);
        return;
      } else if (status === "error") {
        setMeter(null);
        setJob(jobError(body), true);
        return;
      } else {
        if (percent == null) setMeterIndeterminate();
        else setMeter(percent);
        setJob(`Working on ${name}…`, false);
      }

      await sleep(800);
    }

    setMeter(null);
    setJob("This is still running. Files are removed after 30 minutes.", false);
  }

  async function beginDownload(payload, label) {
    if (downloadBusy || !currentManifest || currentManifest.id == null) return;
    downloadBusy = true;
    applyBusy();
    setMeterIndeterminate();
    setJob(`Preparing ${label}.`, false);

    try {
      const response = await fetch("/api/download", requestInit("POST", payload, 45000));
      const body = await readBody(response);
      if (!response.ok || !body || typeof body !== "object" || body.job_id == null) {
        setMeter(null);
        setJob(formatProblem(body, "The download did not start."), true);
        return;
      }
      await pollJob(body.job_id, label);
    } catch (error) {
      setMeter(null);
      setJob(isTimeout(error) ? "The download request timed out." : "Could not reach Kept.", true);
    } finally {
      downloadBusy = false;
      applyBusy();
    }
  }

  function onResultClick(event) {
    const button = event.target instanceof Element ? event.target.closest("button") : null;
    if (!button || !result.contains(button) || button.disabled || downloadBusy) return;
    const extra = buttonPayloads.get(button);
    if (!extra || !currentManifest || currentManifest.id == null) return;
    beginDownload(
      { ...extra, manifest_id: currentManifest.id },
      button.dataset.statusLabel || button.textContent.trim(),
    );
  }

  const batchForm = document.querySelector("#batch-form");
  const batchUrls = document.querySelector("#batch-urls");
  const batchPlaylist = document.querySelector("#batch-playlist");
  const batchAudio = document.querySelector("#batch-audio");
  const batchLookUp = document.querySelector("#batch-look-up");
  const batchDownload = document.querySelector("#batch-download");
  const batchStatus = document.querySelector("#batch-status");
  const batchItems = document.querySelector("#batch-items");
  const batchZip = document.querySelector("#batch-zip");
  let batchBusy = false;

  function batchLines() {
    return String(batchUrls.value || "")
      .split(/\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function setBatchStatus(message, isError) {
    batchStatus.textContent = message;
    batchStatus.classList.toggle("is-error", Boolean(isError));
  }

  function renderBatchItems(items) {
    const rows = Array.isArray(items) ? items : [];
    batchItems.replaceChildren();
    rows.forEach((item, index) => {
      const row = el("li");
      const title = asText(item.title) || asText(item.url) || `Item ${index + 1}`;
      row.append(el("p", "batch-item-title", title));
      const bits = [
        asText(item.status) || "queued",
        asText(item.platform_label) || asText(item.platform),
        asText(item.kind),
        asText(item.error),
        asText(item.filename),
      ].filter(Boolean);
      row.append(el("p", "batch-item-meta", bits.join(" · ")));
      batchItems.append(row);
    });
  }

  async function pollBatchInspect(batchId) {
    const started = Date.now();
    while (Date.now() - started < 20 * 60 * 1000) {
      const response = await fetch(`/api/batch/${encodeURIComponent(batchId)}`, requestInit("GET", undefined, 15000));
      const body = await readBody(response);
      if (!response.ok || !body || typeof body !== "object") {
        setBatchStatus(formatProblem(body, "Could not check the batch."), true);
        return null;
      }
      renderBatchItems(body.items);
      if (body.warning) setBatchStatus(String(body.warning), false);
      if (body.status === "done" || body.status === "error") return body;
      setBatchStatus("Looking up the batch…", false);
      await sleep(800);
    }
    setBatchStatus("The batch lookup is still running.", false);
    return null;
  }

  async function pollBatchDownload(jobId) {
    const started = Date.now();
    while (Date.now() - started < 20 * 60 * 1000) {
      const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, requestInit("GET", undefined, 15000));
      const body = await readBody(response);
      if (!response.ok || !body || typeof body !== "object") {
        setBatchStatus(formatProblem(body, "Could not check the batch download."), true);
        return;
      }
      renderBatchItems(body.items);
      const status = typeof body.status === "string" ? body.status.toLowerCase() : "";
      if (status === "queued" || status === "running") {
        setBatchStatus(status === "queued" ? "Batch download queued." : "Saving the batch…", false);
      } else if (status === "done") {
        const warning = asText(body.warning);
        setBatchStatus(warning ? `Batch saved. ${warning}` : "Batch saved.", false);
        batchZip.hidden = false;
        batchZip.replaceChildren();
        const link = el("a", null, "Download ZIP of the successful files");
        link.href = `/api/jobs/${encodeURIComponent(jobId)}/file`;
        batchZip.append(link);
        return;
      } else if (status === "error") {
        setBatchStatus(jobError(body), true);
        return;
      }
      await sleep(800);
    }
    setBatchStatus("The batch download is still running. Files are removed after 30 minutes.", false);
  }

  async function startBatch(download) {
    const urls = batchLines();
    if (!urls.length) {
      setBatchStatus("Paste a YouTube playlist, or a list of media links, one URL per line.", true);
      batchUrls.focus();
      return;
    }
    batchBusy = true;
    batchLookUp.disabled = true;
    batchDownload.disabled = true;
    batchZip.hidden = true;
    batchZip.textContent = "";
    setBatchStatus(download ? "Starting the batch download…" : "Looking up the batch…", false);
    const payload = {
      urls,
      playlist: Boolean(batchPlaylist.checked),
      audio_only: Boolean(batchAudio.checked),
    };
    try {
      if (!download) {
        const response = await fetch("/api/batch/inspect", requestInit("POST", payload, 60000));
        const body = await readBody(response);
        if (!response.ok || !body || typeof body !== "object" || body.id == null) {
          setBatchStatus(formatProblem(body, "The batch could not be read."), true);
          return;
        }
        renderBatchItems(body.items);
        if (body.warning) setBatchStatus(String(body.warning), false);
        const finished = body.status === "done" || body.status === "error" ? body : await pollBatchInspect(body.id);
        if (!finished) return;
        renderBatchItems(finished.items);
        const failed = list(finished.items).filter((item) => item && item.status === "error").length;
        const found = list(finished.items).filter((item) => item && item.status === "ok").length;
        const warning = asText(finished.warning);
        const summary = `Looked up ${found} item${found === 1 ? "" : "s"}${failed ? `, ${failed} failed` : ""}.`;
        setBatchStatus(warning ? `${summary} ${warning}` : summary, failed > 0 && found === 0);
        return;
      }
      const response = await fetch("/api/batch/download", requestInit("POST", payload, 60000));
      const body = await readBody(response);
      if (!response.ok || !body || typeof body !== "object" || body.job_id == null) {
        setBatchStatus(formatProblem(body, "The batch download did not start."), true);
        return;
      }
      if (body.warning) setBatchStatus(String(body.warning), false);
      await pollBatchDownload(body.job_id);
    } catch (error) {
      setBatchStatus(isTimeout(error) ? "The batch request timed out." : "Could not reach Kept.", true);
    } finally {
      batchBusy = false;
      batchLookUp.disabled = false;
      batchDownload.disabled = false;
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (lookupBusy) return;
    lookup(urlInput.value);
  });

  batchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (batchBusy) return;
    startBatch(false);
  });

  batchDownload.addEventListener("click", () => {
    if (batchBusy) return;
    startBatch(true);
  });

  urlInput.addEventListener("input", () => {
    urlInput.removeAttribute("aria-invalid");
  });

  document.addEventListener("paste", (event) => {
    const target = event.target;
    if (target === urlInput || target === batchUrls) return;
    if (target instanceof HTMLElement && (target.closest("textarea") || target.isContentEditable)) return;
    const text = event.clipboardData ? event.clipboardData.getData("text") : "";
    const parsed = parsePublicUrl(text);
    if (!parsed) return;
    event.preventDefault();
    urlInput.value = parsed;
    urlInput.removeAttribute("aria-invalid");
    urlInput.focus();
  });

  result.addEventListener("click", onResultClick);
  loadHealth();
})();
