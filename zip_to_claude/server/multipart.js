// Minimal, dependency-free multipart/form-data parser.
// Good enough for our upload form: a handful of fields + a few files.

function parseContentType(header) {
  // e.g. multipart/form-data; boundary=----WebKitFormBoundaryXXXX
  const parts = header.split(';').map(s => s.trim());
  const boundaryPart = parts.find(p => p.toLowerCase().startsWith('boundary='));
  if (!boundaryPart) return null;
  return boundaryPart.slice('boundary='.length).replace(/^"|"$/g, '');
}

function splitBuffer(buffer, delimiter) {
  const chunks = [];
  let start = 0;
  while (true) {
    const idx = buffer.indexOf(delimiter, start);
    if (idx === -1) {
      chunks.push(buffer.slice(start));
      break;
    }
    chunks.push(buffer.slice(start, idx));
    start = idx + delimiter.length;
  }
  return chunks;
}

function parseHeaders(headerBlock) {
  const headers = {};
  const lines = headerBlock.split('\r\n').filter(Boolean);
  for (const line of lines) {
    const idx = line.indexOf(':');
    if (idx === -1) continue;
    const key = line.slice(0, idx).trim().toLowerCase();
    const value = line.slice(idx + 1).trim();
    headers[key] = value;
  }
  return headers;
}

function parseContentDisposition(value) {
  const result = {};
  const parts = value.split(';').map(s => s.trim());
  for (const part of parts) {
    if (part.startsWith('form-data')) continue;
    const idx = part.indexOf('=');
    if (idx === -1) continue;
    const key = part.slice(0, idx).trim();
    let val = part.slice(idx + 1).trim();
    val = val.replace(/^"|"$/g, '');
    result[key] = val;
  }
  return result;
}

/**
 * Parses a multipart/form-data Buffer.
 * Returns { fields: {name: value}, files: [{name, filename, contentType, data}] }
 */
function parseMultipart(buffer, contentTypeHeader) {
  const boundary = parseContentType(contentTypeHeader);
  if (!boundary) throw new Error('No multipart boundary found');

  const delimiter = Buffer.from('--' + boundary);
  const rawParts = splitBuffer(buffer, delimiter);

  const fields = {};
  const files = [];

  for (let raw of rawParts) {
    // Trim leading \r\n and trailing \r\n / --\r\n
    if (raw.length === 0) continue;
    if (raw.slice(0, 2).toString() === '--') continue; // closing boundary
    let part = raw;
    if (part.slice(0, 2).toString('latin1') === '\r\n') part = part.slice(2);
    if (part.slice(-2).toString('latin1') === '\r\n') part = part.slice(0, -2);
    if (part.length === 0) continue;

    const headerEndIdx = part.indexOf('\r\n\r\n');
    if (headerEndIdx === -1) continue;
    const headerBlock = part.slice(0, headerEndIdx).toString('latin1');
    const body = part.slice(headerEndIdx + 4);

    const headers = parseHeaders(headerBlock);
    const disposition = headers['content-disposition'];
    if (!disposition) continue;
    const dispositionParams = parseContentDisposition(disposition);

    if (dispositionParams.filename !== undefined) {
      if (dispositionParams.filename === '') continue; // empty file input
      files.push({
        name: dispositionParams.name,
        filename: dispositionParams.filename,
        contentType: headers['content-type'] || 'application/octet-stream',
        data: body,
      });
    } else {
      fields[dispositionParams.name] = body.toString('utf8');
    }
  }

  return { fields, files };
}

module.exports = { parseMultipart };
