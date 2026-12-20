import { readFile, writeFile, mkdir, copyFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const root = fileURLToPath(new URL("../", import.meta.url));
const read = (name) => readFile(path.join(root, name), "utf8");
const [html, css, app, data, photo] = await Promise.all([
  read("index.html"), read("styles.css"), read("app.js"), read("data/timetable.json"),
  readFile(path.join(root, "assets/baby.png"))
]);
const embeddedData = data.trim().replaceAll("<", "\\u003c");
const preview = html
  .replace(/^    <link rel="(?:manifest|icon|apple-touch-icon|apple-touch-startup-image)".*\n/gm, "")
  .replace(/    <link rel="stylesheet"[^>]+>/, () => `    <style>\n${css.trim()}\n    </style>`)
  .replace('src="assets/baby.png"', `src="data:image/png;base64,${photo.toString("base64")}"`)
  .replace(/    <script src="app\.js(?:\?v=\d+)?" defer><\/script>/, () =>
    `    <script type="application/json" id="embeddedTimetable">\n${embeddedData}\n    </script>\n    <script>\n${app.trim()}\n    </script>`
  );

const output = path.join(root, "outputs");
const bundle = path.join(output, "atsubetsu-bus-pwa");
const files = [
  "app.js", "index.html", "styles.css", "sw.js", "manifest.webmanifest", "README.md",
  "preview_server.py", "start-preview.bat", "data/timetable.json", "data/source-fingerprints.json",
  "assets/baby.png", "assets/icon.svg", "assets/icon-192.png", "assets/icon-512.png",
  "assets/apple-touch-icon.png", "assets/splash-1170x2532.png",
  "scripts/check_timetable_updates.py", "scripts/jr_stop_timetables.py", "scripts/requirements.txt",
  "scripts/build_previews.mjs", ".github/workflows/check-timetable.yml"
];

if (!preview.includes('id="embeddedTimetable"') || !preview.includes("<style>")) {
  throw new Error("Preview asset tags were not found");
}
await mkdir(bundle, { recursive: true });
await writeFile(path.join(output, "atsubetsu-bus-preview.html"), preview);
for (const name of files) {
  const dest = path.join(bundle, name);
  await mkdir(path.dirname(dest), { recursive: true });
  await copyFile(path.join(root, name), dest);
}

// Archive only the deployable files, including the normally hidden .github directory.
const result = spawnSync("python", ["-B", "-c", [
  "import sys, zipfile",
  "with zipfile.ZipFile(sys.argv[1], 'w', zipfile.ZIP_DEFLATED) as archive:",
  "    for file in sys.argv[2:]: archive.write(file, file)",
].join("\n"), path.join(output, "atsubetsu-bus-pwa.zip"), ...files
], { cwd: bundle, stdio: "inherit" });
if (result.error) throw result.error;
if (result.status !== 0) process.exitCode = result.status || 1;
