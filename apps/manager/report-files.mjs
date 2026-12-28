import { openSync, closeSync, constants, fstatSync, readSync, realpathSync, lstatSync } from 'node:fs';
import { resolve } from 'node:path';
import { createHash } from 'node:crypto';

const { O_RDONLY, O_DIRECTORY, O_NOFOLLOW, O_NONBLOCK } = constants;
export const object = item => item && typeof item === 'object' && !Array.isArray(item);
export const nonnegative = value => Number.isSafeInteger(value) && value >= 0;
export const fraction = value => Number.isFinite(value) && value >= 0 && value <= 1;

export function check(valid, field) {
  if (!valid) throw new Error(`仿真结果无效（${field}）`);
}

// JSON.parse accepts duplicate keys and keeps only the last. Check for those
// (including escaped spellings), excessive nesting and non-finite numbers.
export function parseObject(text, name, { integersOnly = false } = {}) {
  // Bound nesting before allocating the object graph in JSON.parse.
  const stack = [];
  const tokens = /"(?:[^"\\]|\\.)*"(\s*:)?|[\[\]{}]|-?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?/gu;
  for (const [token, key] of text.matchAll(tokens)) {
    if (key) {
      const field = JSON.parse(token.slice(0, -key.length));
      const keys = stack.at(-1);
      check(!keys.has(field) && keys.size < 512, name);
      keys.add(field);
    } else if (token === '{' || token === '[') {
      check(stack.length < 32, name);
      stack.push(token === '{' ? new Set() : null);
    } else if (token === '}' || token === ']') stack.pop();
    else if (token[0] !== '"') {
      // Integer-only schemas must distinguish 1 from 1.0 before JSON.parse.
      check(Number.isFinite(Number(token)) && (!integersOnly || !/[.eE]/.test(token)), name);
    }
  }
  const value = JSON.parse(text);
  check(object(value), name);
  return value;
}

// The CLI selects a trusted local directory once. Pin its descriptor while
// opening fixed names on Linux. Never follow report links, named
// pipes, manifest references or a filename received from the HTTP client.
export function readBytes(dir, name, limit, digests) {
  let fd;
  try {
    fd = openSync(`/proc/self/fd/${dir}/${name}`, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    const stat = fstatSync(fd);
    check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= limit, name);
    const data = Buffer.alloc(stat.size + 1);
    let size = 0;
    while (size < data.length) {
      const count = readSync(fd, data, size, data.length - size);
      if (!count) break;
      size += count;
    }
    check(size === stat.size, name);
    const bytes = data.subarray(0, size);
    // Hash exactly the bytes parsed from this descriptor. Do not reopen a
    // path to validate a reference report after the contents may have changed.
    digests?.set(name, createHash('sha256').update(bytes).digest('hex'));
    return bytes;
  } catch {
    throw new Error(`仿真结果无效，检查 ${name} 的文件类型与大小`);
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

export function fileDigest(dir, name, limit) {
  const digests = new Map();
  readBytes(dir, name, limit, digests);
  return digests.get(name);
}

export function readText(dir, name, limit, digests) {
  const bytes = readBytes(dir, name, limit, digests);
  try { return new TextDecoder('utf-8', { fatal: true }).decode(bytes); }
  catch { throw new Error(`仿真结果无效，检查 ${name} 的 UTF-8 编码`); }
}

export function readJSON(dir, name, limit, digests) {
  const text = readText(dir, name, limit, digests);
  try { return parseObject(text, name); }
  catch { throw new Error(`仿真结果无效，检查 ${name} 的 JSON 格式`); }
}

export function fields(record, keys, accepts = nonnegative) {
  return Object.fromEntries(keys.map(key => {
    const value = record[key] ?? null;
    check(value === null || accepts(value), key);
    return [key, value];
  }));
}

const openFlags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW;
const entry = (dir, name) => `/proc/self/fd/${dir}/${name}`;

export function hasEntry(dir, name) {
  return !!lstatSync(entry(dir, name), { throwIfNoEntry: false });
}

export function inDirectory(path, callback) {
  let dir;
  try {
    const location = resolve(path);
    check(realpathSync(location) === location, 'directory');
    dir = openSync(location, openFlags);
  } catch {
    throw new Error('仿真结果目录无效，请指定可读取且不含符号链接的本地目录');
  }
  try { return callback(dir); }
  finally { closeSync(dir); }
}

// Callers supply literal names, one of eight registered P3 run IDs or a
// design key verified against the fixed design.json index, never an HTTP key.
export function inChild(dir, name, callback) {
  check(typeof name === 'string' && /^[a-z0-9-]{1,48}$/.test(name), 'directory');
  let child;
  try { child = openSync(entry(dir, name), openFlags); }
  catch { throw new Error('仿真结果子目录无效，不接受符号链接'); }
  try { return callback(child); }
  finally { closeSync(child); }
}
