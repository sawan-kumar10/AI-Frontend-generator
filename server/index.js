require('./loadEnv'); // app/.env -> process.env (before anything else)

const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawn } = require('child_process');
const { parseMultipart } = require('./multipart');

const ROOT = path.join(__dirname, '..');
const PUBLIC_DIR = path.join(ROOT, 'public');
const UPLOADS_DIR = path.join(ROOT, 'uploads');
const OUTPUTS_DIR = path.join(ROOT, 'outputs');
const PY_PROJECT_DIR = path.join(__dirname, 'module_generator');
const PORT = process.env.PORT || 3000;
const ORCH_HOST = process.env.ORCH_HOST || '127.0.0.1';
const ORCH_PORT = process.env.ORCH_PORT || 8000;
const MAX_BODY_BYTES = 50 * 1024 * 1024; // 50MB cap on the whole upload

for (const dir of [UPLOADS_DIR, OUTPUTS_DIR]) {
  fs.mkdirSync(dir, { recursive: true });
}

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

function sendJSON(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(body);
}

function serveStatic(req, res) {
  let reqPath = decodeURIComponent(req.url.split('?')[0]);
  if (reqPath === '/') reqPath = '/index.html';
  const filePath = path.join(PUBLIC_DIR, reqPath);
  if (!filePath.startsWith(PUBLIC_DIR)) {
    res.writeHead(403);
    return res.end('Forbidden');
  }
  fs.readFile(filePath, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'text/plain' });
      return res.end('Not found');
    }
    const ext = path.extname(filePath);
    res.writeHead(200, { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' });
    res.end(data);
  });
}

const OUTPUT_MIME = {
  '.json': 'application/json; charset=utf-8',
  '.zip': 'application/zip',
  '.patch': 'text/plain; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.log': 'text/plain; charset=utf-8',
};
// html is rendered inline (preview iframe); everything else downloads.
const OUTPUT_INLINE = new Set(['.html']);

function serveOutputFile(req, res) {
  // /outputs/<runId>/<path...>
  const reqPath = decodeURIComponent(req.url.split('?')[0]);
  const rel = reqPath.replace(/^\/outputs\//, '');
  const filePath = path.join(OUTPUTS_DIR, rel);
  if (!filePath.startsWith(OUTPUTS_DIR)) {
    res.writeHead(403);
    return res.end('Forbidden');
  }
  fs.readFile(filePath, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'text/plain' });
      return res.end('Not found');
    }
    const ext = path.extname(filePath);
    const headers = { 'Content-Type': OUTPUT_MIME[ext] || 'application/octet-stream' };
    if (!OUTPUT_INLINE.has(ext)) {
      headers['Content-Disposition'] = `attachment; filename="${path.basename(filePath)}"`;
    }
    res.writeHead(200, headers);
    res.end(data);
  });
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', (chunk) => {
      total += chunk.length;
      if (total > MAX_BODY_BYTES) {
        reject(new Error('Upload too large (50MB limit)'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

// ---------------------------------------------------------------------------
// Orchestrator (Python FastAPI job API) — spawned as a child process and
// proxied. The browser only ever talks to this Node origin; Node forwards the
// job calls to the orchestrator so there is no CORS / second-port dance.
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Resolve which Python interpreter to spawn.
//
// Hardcoding 'python3' breaks on Windows: python.org / venv installs there
// only ever produce python.exe, never python3.exe, so `spawn('python3', ...)`
// either fails outright (ENOENT) or — worse — silently resolves to some other
// python3 on PATH (e.g. a Microsoft Store app-execution-alias stub, or a
// completely separate install) that was never `pip install -r requirements.txt`'d
// into. That second case is the sneaky one: Stage 1-3 (stdlib + urllib only)
// still work fine, so the app *looks* healthy, and only Stage 4's
// openhands-sdk import silently fails — exactly the "openhands-sdk not
// installed" symptom, even though you definitely ran the install.
//
// Fix: prefer the *activated venv's own interpreter* (Python sets VIRTUAL_ENV
// when a venv is active) so we guarantee it's the same environment the
// requirements were installed into. Fall back to 'python3', then 'python'.
function resolvePythonExecutable() {
  const venv = process.env.VIRTUAL_ENV;
  if (venv) {
    const candidate = process.platform === 'win32'
      ? path.join(venv, 'Scripts', 'python.exe')
      : path.join(venv, 'bin', 'python');
    if (fs.existsSync(candidate)) return candidate;
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}

const PYTHON_BIN = resolvePythonExecutable();

function startOrchestrator() {
  console.log(`[orchestrator] launching with interpreter: ${PYTHON_BIN}`);
  const proc = spawn(PYTHON_BIN, ['orchestrator/server.py'], {
    cwd: PY_PROJECT_DIR,
    env: {
      ...process.env,
      ORCH_PORT: String(ORCH_PORT),
      // Point history scanning at the same folder the dashboard serves previews from.
      MODGEN_OUTPUTS_DIR: OUTPUTS_DIR,
    },
  });
  proc.stdout.on('data', (d) => process.stdout.write(`[orchestrator] ${d}`));
  proc.stderr.on('data', (d) => process.stderr.write(`[orchestrator] ${d}`));
  proc.on('exit', (code) => console.error(`[orchestrator] exited with code ${code}`));
  process.on('exit', () => proc.kill());
  process.on('SIGINT', () => { proc.kill(); process.exit(0); });
  return proc;
}

function orchRequest(method, orchPath, jsonBody) {
  return new Promise((resolve) => {
    const data = jsonBody ? Buffer.from(JSON.stringify(jsonBody)) : null;
    const options = {
      host: ORCH_HOST,
      port: ORCH_PORT,
      method,
      path: orchPath,
      headers: { 'Content-Type': 'application/json' },
    };
    if (data) options.headers['Content-Length'] = data.length;
    const r = http.request(options, (resp) => {
      const chunks = [];
      resp.on('data', (c) => chunks.push(c));
      resp.on('end', () => {
        const raw = Buffer.concat(chunks).toString('utf8');
        let parsed = null;
        try { parsed = raw ? JSON.parse(raw) : null; } catch (e) { parsed = { raw }; }
        resolve({ status: resp.statusCode, body: parsed });
      });
    });
    r.on('error', (err) => resolve({ status: 502, body: { error: 'orchestrator unreachable: ' + err.message } }));
    if (data) r.write(data);
    r.end();
  });
}

// POST /api/jobs — multipart upload -> save files -> start an orchestrator job.
async function handleCreateJob(req, res) {
  let raw;
  try {
    raw = await readBody(req);
  } catch (e) {
    return sendJSON(res, 413, { error: e.message });
  }

  let parsed;
  try {
    parsed = parseMultipart(raw, req.headers['content-type'] || '');
  } catch (e) {
    return sendJSON(res, 400, { error: 'Failed to parse upload: ' + e.message });
  }

  const { fields, files } = parsed;
  const description = (fields.description || '').trim();
  if (!description) {
    return sendJSON(res, 400, { error: 'Module description is required.' });
  }

  const fileByField = {};
  for (const f of files) fileByField[f.name] = f;
  if (!fileByField.repo || !fileByField.design_system || !fileByField.api) {
    return sendJSON(res, 400, {
      error: 'All three files are required: repo, design_system, and api reference.',
    });
  }

  const runId = crypto.randomBytes(8).toString('hex');
  const runUploadDir = path.join(UPLOADS_DIR, runId);
  const runOutDir = path.join(OUTPUTS_DIR, runId);
  fs.mkdirSync(runUploadDir, { recursive: true });
  fs.mkdirSync(runOutDir, { recursive: true });

  const repoPath = path.join(runUploadDir, fileByField.repo.filename);
  const dsPath = path.join(runUploadDir, fileByField.design_system.filename);
  const apiPath = path.join(runUploadDir, fileByField.api.filename);
  fs.writeFileSync(repoPath, fileByField.repo.data);
  fs.writeFileSync(dsPath, fileByField.design_system.data);
  fs.writeFileSync(apiPath, fileByField.api.data);

  const startBody = {
    repo_path: repoPath,
    design_system_path: dsPath,
    api_path: apiPath,
    api_format: fields.api_format || 'markdown',
    description,
    llm_provider: fields.llm_provider || 'auto',
    openai_model: fields.openai_model || 'gpt-4o',
    force_heuristic: fields.heuristic === 'on' || fields.heuristic === 'true',
    use_llm_coverage: fields.use_llm_coverage === 'on' || fields.use_llm_coverage === 'true',
    out_dir: runOutDir,
  };

  const { status, body } = await orchRequest('POST', '/jobs', startBody);
  sendJSON(res, status, body || { error: 'no response from orchestrator' });
}

// Proxy the remaining job endpoints (GET status, approve/reject/revise, etc.).
async function handleJobProxy(req, res) {
  const url = new URL(req.url, `http://${req.headers.host}`);
  const orchPath = url.pathname.replace(/^\/api/, '') + (url.search || '');

  if (req.method === 'GET') {
    const { status, body } = await orchRequest('GET', orchPath, null);
    return sendJSON(res, status, body);
  }
  if (req.method === 'POST') {
    let bodyObj = {};
    try {
      const raw = await readBody(req);
      if (raw && raw.length) bodyObj = JSON.parse(raw.toString('utf8'));
    } catch (e) { /* empty/invalid body is fine for approve/reject */ }
    const { status, body } = await orchRequest('POST', orchPath, bodyObj);
    return sendJSON(res, status, body);
  }
  res.writeHead(405);
  res.end('Method not allowed');
}

const server = http.createServer((req, res) => {
  const pathname = req.url.split('?')[0];

  if (req.method === 'POST' && pathname === '/api/jobs') {
    return handleCreateJob(req, res).catch((e) => {
      sendJSON(res, 500, { error: 'Unexpected server error: ' + e.message });
    });
  }
  if (pathname.startsWith('/api/jobs/')) {
    return handleJobProxy(req, res).catch((e) => {
      sendJSON(res, 500, { error: 'Unexpected server error: ' + e.message });
    });
  }
  if (req.method === 'GET' && pathname === '/api/history') {
    return handleJobProxy(req, res).catch((e) => {
      sendJSON(res, 500, { error: 'Unexpected server error: ' + e.message });
    });
  }
  if (req.method === 'GET' && pathname.startsWith('/outputs/')) {
    return serveOutputFile(req, res);
  }
  if (req.method === 'GET') {
    return serveStatic(req, res);
  }
  res.writeHead(404);
  res.end('Not found');
});

startOrchestrator();
server.listen(PORT, () => {
  const hasOpenAI = Boolean(process.env.OPENAI_API_KEY);
  const hasAnthropic = Boolean(process.env.ANTHROPIC_API_KEY);
  console.log(`AI Module Generator web UI running at http://localhost:${PORT}`);
  console.log(`Orchestrator job API proxied from http://${ORCH_HOST}:${ORCH_PORT}`);
  console.log(`LLM keys: OpenAI=${hasOpenAI ? 'yes' : 'no'}, Anthropic=${hasAnthropic ? 'yes' : 'no'} (from app/.env or shell)`);
});
