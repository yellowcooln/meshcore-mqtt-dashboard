#!/usr/bin/env node

const { once } = require('node:events');
const { MeshCoreKeyStore } = require('@michaelhart/meshcore-decoder/dist/crypto/key-manager.js');
const { GroupTextPayloadDecoder } = require('@michaelhart/meshcore-decoder/dist/decoder/payload-decoders/group-text.js');

function normalizeRawHex(value) {
  return typeof value === 'string' && value.length <= 2048 ? value.trim().toUpperCase() : '';
}

function extractGroupTextPayload(rawHex) {
  if (!/^[0-9A-F]+$/.test(rawHex) || rawHex.length < 6 || rawHex.length % 2 !== 0) {
    return null;
  }
  const raw = Buffer.from(rawHex, 'hex');
  if (raw.length < 3) {
    return null;
  }
  if ((raw[0] >> 2) !== 5) return null;
  const route = raw[0] & 3;
  const offset = route === 0 || route === 3 ? 5 : 1;
  if (offset >= raw.length) return null;
  const pathLen = raw[offset];
  const pathHashSize = ((pathLen >> 6) & 0x03) + 1;
  const pathHashCount = pathLen & 0x3F;
  const pathBytes = pathHashSize * pathHashCount;
  if (pathHashSize === 4 || pathBytes > 64) return null;
  const payloadOffset = offset + 1 + pathBytes;
  const ciphertextBytes = raw.length - payloadOffset - 3;
  if (ciphertextBytes <= 0 || ciphertextBytes % 16 !== 0) {
    return null;
  }
  return new Uint8Array(raw.subarray(payloadOffset));
}

function decodePacket(rawHex, keyStore) {
  try {
    const payload = extractGroupTextPayload(rawHex);
    if (!payload) {
      return null;
    }
    const decoded = GroupTextPayloadDecoder.decode(payload, { keyStore });
    const decrypted = decoded && decoded.decrypted;
    if (!decrypted || typeof decrypted.message !== 'string') {
      return null;
    }
    const message = decrypted.message.trim();
    if (!message) {
      return null;
    }
    const sender = typeof decrypted.sender === 'string' && decrypted.sender.trim()
      ? decrypted.sender.trim()
      : '';
    return {
      sender_timestamp: Number(decrypted.timestamp || 0),
      flags: Number(decrypted.flags || 0),
      text: sender ? `${sender}: ${message}` : message,
    };
  } catch (_error) {
    return null;
  }
}

let currentKey;
let keyStore;

function decodeRequest(input) {
  const payload = JSON.parse(input || '{}');
  const channelKey = typeof payload?.channelKey === 'string' ? payload.channelKey.trim().toLowerCase() : '';
  const results = {};
  if (!/^[0-9a-f]{32}$/.test(channelKey) || !Array.isArray(payload.rawHexes)) {
    return { results };
  }
  if (channelKey !== currentKey) {
    keyStore = new MeshCoreKeyStore({ channelSecrets: [channelKey] });
    currentKey = channelKey;
  }
  for (const value of payload.rawHexes) {
    const rawHex = normalizeRawHex(value);
    if (!rawHex) continue;
    const decoded = decodePacket(rawHex, keyStore);
    if (decoded) results[rawHex] = decoded;
  }
  return { results };
}

async function main() {
  const worker = process.argv[2] === '--worker';
  let input = '';
  process.stdin.setEncoding('utf8');
  for await (const chunk of process.stdin) {
    input += chunk;
    // One request per line on the private worker pipe; one JSON document
    // (including pretty-printed input) to EOF for the original CLI.
    let end;
    while (worker && (end = input.indexOf('\n')) !== -1) {
      let response;
      try {
        response = decodeRequest(input.slice(0, end));
      } catch {
        response = { error: 'invalid_request' };
      }
      input = input.slice(end + 1);
      if (!process.stdout.write(JSON.stringify(response) + '\n')) {
        await once(process.stdout, 'drain');
      }
    }
    if (input.length > 2 * 1024 * 1024) throw new Error('Request too large');
  }
  if (!worker) process.stdout.write(JSON.stringify(decodeRequest(input)));
}

main().catch(() => {
  // Parser diagnostics can contain the channel secret or packet text.
  process.stderr.write('Battery decoder failed\n');
  process.exitCode = 1;
});
