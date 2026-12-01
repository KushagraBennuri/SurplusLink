import { createServer } from "node:http";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const PUBLIC_DIR = path.join(__dirname, "public");
const STATIC_DIR = path.join(__dirname, "static");
const BRIDGE_SCRIPT = path.join(__dirname, "web_bridge.py");

// In AI Studio nodejs22 containers, PORT=8080 may belong to nginx while DEFAULT_APP_PORT=3000 is the applet target.
const APP_PORT = Number(process.env.SURPLUSLINK_PORT || process.env.DEFAULT_APP_PORT || 3000);
const HOST = "0.0.0.0";

function loadLocalEnv() {
  for (const envName of [".env", ".env.local"]) {
    const full = path.join(__dirname, envName);
    if (!fs.existsSync(full)) continue;
    const lines = fs.readFileSync(full, "utf8").split(/\r?\n/);
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line || line.startsWith("#")) continue;
      const eq = line.indexOf("=");
      if (eq <= 0) continue;
      const key = line.slice(0, eq).trim();
      let val = line.slice(eq + 1).trim();
      if (
        (val.startsWith('"') && val.endsWith('"')) ||
        (val.startsWith("'") && val.endsWith("'"))
      ) {
        val = val.slice(1, -1);
      }
      if (!process.env[key]) {
        process.env[key] = val;
      }
    }
  }
}

loadLocalEnv();

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".webmanifest": "application/manifest+json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
};

function runBridge(action, payload = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", [BRIDGE_SCRIPT, action], {
      cwd: __dirname,
      env: process.env,
      stdio: ["pipe", "pipe", "pipe"],
    });

    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });

    child.on("error", (err) => reject(err));
    child.on("close", (code) => {
      const trimmed = stdout.trim();
      if (trimmed) {
        try {
          const parsed = JSON.parse(trimmed);
          if (parsed && parsed.ok === false && code !== 0) {
            resolve(parsed);
            return;
          }
          resolve(parsed);
          return;
        } catch {
          // Fall through to error handling
        }
      }
      reject(
        new Error(
          stderr.trim() || trimmed || `Python bridge exited with status ${code}`
        )
      );
    });

    child.stdin.write(JSON.stringify(payload ?? {}));
    child.stdin.end();
  });
}

function sendJson(res, statusCode, body) {
  const json = JSON.stringify(body);
  res.writeHead(statusCode, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
  });
  res.end(json);
}

function serveStaticFile(res, baseDir, relPath) {
  const safeRel = path.normalize(relPath).replace(/^(\.\.(\/|\\|$))+/, "");
  const fullPath = path.join(baseDir, safeRel);
  if (!fullPath.startsWith(baseDir) || !fs.existsSync(fullPath)) {
    return false;
  }
  const stat = fs.statSync(fullPath);
  if (!stat.isFile()) return false;
  const ext = path.extname(fullPath).toLowerCase();
  const baseName = path.basename(fullPath);
  const headers = {
    "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
    "Cache-Control":
      ext === ".html" || ext === ".webmanifest" || baseName === "sw.js"
        ? "no-cache, no-store, must-revalidate"
        : "public, max-age=300",
  };
  if (baseName === "sw.js") {
    headers["Service-Worker-Allowed"] = "/";
  }
  res.writeHead(200, headers);
  fs.createReadStream(fullPath).pipe(res);
  return true;
}

function readRequestJson(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > 8 * 1024 * 1024) {
        reject(new Error("Request body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8").trim();
      if (!raw) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(raw));
      } catch {
        reject(new Error("Invalid JSON request body"));
      }
    });
    req.on("error", reject);
  });
}

const API_ROUTES = new Map([
  ["GET /api/health", "health"],
  ["GET /api/bootstrap", "bootstrap"],
  ["POST /api/login", "login"],
  ["POST /api/logout", "logout"],
  ["POST /api/intake/parse", "parse_intake"],
  ["POST /api/surplus", "post_surplus"],
  ["POST /api/offers/respond", "respond_ngo_offer"],
  ["POST /api/offers/escalate", "escalate_ngo_offer"],
  ["POST /api/offers/priority", "create_priority_offer"],
  ["POST /api/driver-offers/create", "create_driver_offer"],
  ["POST /api/driver-offers/broadcast", "broadcast_driver_offers"],
  ["POST /api/driver-offers/respond", "respond_driver_offer"],
  ["POST /api/driver-offers/escalate", "escalate_driver_offer"],
  ["POST /api/driver-pickups/opt-in", "opt_in_driver_pickup"],
  ["POST /api/driver-pickups/release", "release_driver_pickup"],
  ["POST /api/listings/deliver", "mark_delivered"],
  ["POST /api/listings/ngo-cancel", "ngo_cancel_pickup"],
  ["POST /api/listings/rescind", "donor_rescind"],
  ["GET /api/openrouter/models", "list_openrouter_models"],
  ["POST /api/demo/reset", "reset_demo"],
]);

const server = createServer(async (req, res) => {
  try {
    const reqUrl = new URL(req.url || "/", `http://${req.headers.host || "localhost"}`);
    const pathname = reqUrl.pathname;
    const routeKey = `${req.method || "GET"} ${pathname}`;

    if (API_ROUTES.has(routeKey)) {
      const action = API_ROUTES.get(routeKey);
      let payload = {};
      if (req.method === "GET") {
        payload = {
          sid: reqUrl.searchParams.get("sid") || "",
          selected_listing_id: reqUrl.searchParams.get("listing") || "",
          free_only: reqUrl.searchParams.get("free_only") === "1",
          vision_only: reqUrl.searchParams.get("vision_only") === "1",
        };
      } else {
        payload = await readRequestJson(req);
      }
      const data = await runBridge(action, payload);
      sendJson(res, data && data.ok === false ? 400 : 200, data);
      return;
    }

    if (pathname === "/sw.js") {
      if (serveStaticFile(res, STATIC_DIR, "sw.js")) return;
    }
    if (pathname === "/manifest.webmanifest") {
      if (serveStaticFile(res, STATIC_DIR, "manifest.webmanifest")) return;
    }
    if (pathname.startsWith("/~/+/app/static/")) {
      const rel = pathname.slice("/~/+/app/static/".length);
      if (serveStaticFile(res, STATIC_DIR, rel)) return;
    }
    if (pathname.startsWith("/app/static/")) {
      const rel = pathname.slice("/app/static/".length);
      if (serveStaticFile(res, STATIC_DIR, rel)) return;
    }
    if (pathname.startsWith("/static/")) {
      const rel = pathname.slice("/static/".length);
      if (serveStaticFile(res, STATIC_DIR, rel)) return;
    }

    if (pathname === "/" || pathname === "/index.html") {
      if (serveStaticFile(res, PUBLIC_DIR, "index.html")) return;
      const preview = await runBridge("render_preview_html", {});
      res.writeHead(200, {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
      });
      res.end(preview.html || "");
      return;
    } else {
      const cleanRel = pathname.replace(/^\/+/, "");
      if (serveStaticFile(res, PUBLIC_DIR, cleanRel)) return;
    }

    if (pathname.startsWith("/api/")) {
      sendJson(res, 404, { ok: false, error: "API route not found" });
      return;
    }

    if (serveStaticFile(res, PUBLIC_DIR, "index.html")) return;
    const fallbackPreview = await runBridge("render_preview_html", {});
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(fallbackPreview.html || "");
  } catch (err) {
    sendJson(res, 500, { ok: false, error: err?.message || "Internal server error" });
  }
});

server.listen(APP_PORT, HOST, () => {
  console.log(`SurplusLink Mysuru dev server listening on http://${HOST}:${APP_PORT}`);
});
