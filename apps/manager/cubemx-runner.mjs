import { spawn } from 'node:child_process';
import { realpathSync, lstatSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual as same } from 'node:util';
import { loadCubeReport } from './cubemx-report.mjs';
import { inDirectory, inChild, fileDigest, readJSON } from './report-files.mjs';

const repo = fileURLToPath(new URL('../../', import.meta.url));
const program = fileURLToPath(new URL('rebuild_cube.py', import.meta.url));
const name = 'SiANT_H723ZE';
const code = tag => Object.assign(new Error(tag), { code: tag });
const requireProof = value => { if (!value) throw code('UNBOUND_ARTIFACT'); };
const expectedSettings = rx => ({ rx_stream: rx, tx_stream: 1, rx_pin: 'PD9', tx_pin: 'PD8',
  baud: 3000000, timeout_ms: 20, uart_source: 'PLL2_Q' });
const stable = ['vendor_tree_sha256', 'identity_sha256', 'vectors_sha256', 'build_id', 'bin_sha256', 'hex_sha256'];

// Only current, pinned Linux reports can serve as a baseline. Older reports
// remain viewable but cannot be used to configure a generator invocation.
export function eligibleBaseline(report) {
  const stream = report?.settings?.rx_stream;
  return report?.available && report.command?.status === 'linked_only' &&
    report.command.driver === 'h723ze-cubemx-hal-v1' && report.command.ram_boot_check === false &&
    [0,2].includes(stream) && same(report.settings, expectedSettings(stream)) &&
    report.cube === '6.18.1' && report.firmware === 'STM32Cube FW_H7 V1.13.1' &&
    report.source_complete && report.native_differences === 0 && report.command.clean_rebuild_match &&
    stable.every(key => report.command[key]);
}

function resourcesMatch(a, b) {
  return ['settings', 'cpu_hz', 'uart_hz', 'part', 'package', 'firmware', 'cube', 'db', 'pin_table',
    'source_complete', 'native_differences'].every(key => same(a[key], b[key]));
}

// The baseline is a trusted archive. The new files are still in our private
// output, so bind their actual bytes to all reported identities. Never
// download, run or expose the compiled firmware to the browser.
export function compareBuild(dir, baseline) {
  const generated = loadCubeReport(join(dir, 'generated'));
  const command = loadCubeReport(join(dir, 'command'));
  const rx = baseline.settings.rx_stream;
  requireProof(eligibleBaseline(baseline) && eligibleBaseline(command) &&
    command.settings.rx_stream === rx && resourcesMatch(generated, command) &&
    generated.ioc.sha256 === command.ioc.sha256);
  const input_sha256 = inDirectory(join(dir, 'generated'), source => {
    const board = readJSON(source, 'board-report.json', 256 * 1024);
    requireProof(board.schema_version === 1 && board.generator_verified === true &&
      board.hardware_verified === false && board.flashed === false && board.deployable === false &&
      board.native_runtime_linked === false && board.rx_stream === rx && same(board.settings, command.settings) &&
      same(board.clean_rebuild_match, ['bin', 'hex']) &&
      board.input_sha256 === fileDigest(source, name + '.ioc', 128 * 1024) &&
      board.pinout_sha256 === fileDigest(source, 'pinout.csv', 512 * 1024));
    return board.input_sha256;
  });
  inDirectory(join(dir, 'command'), target => {
    requireProof(fileDigest(target, 'identity.json', 128 * 1024) === command.command.identity_sha256 &&
      fileDigest(target, 'vectors.json', 128 * 1024) === command.command.vectors_sha256);
    inChild(target, 'arm-build', objects => {
      for (const ext of ['bin', 'hex', 'elf']) {
        requireProof(fileDigest(objects, name + '.' + ext, 8 * 1024 * 1024) === command.command[ext + '_sha256']);
      }
    });
  });
  const fingerprints = [...stable, 'elf_sha256', 'source_tree_sha256', 'evidence_sha256'].map(key => {
    const value = owner => key === 'evidence_sha256' ? owner[key] : owner.command[key];
    const before = value(baseline), after = value(command);
    return { key, before, after, match: before === after, required: stable.includes(key) };
  });
  const resources_match = resourcesMatch(baseline, command);
  const matches = resources_match && fingerprints.every(row => !row.required || row.match);
  return {
    matches, resources_match, fingerprints, input_sha256, rx_stream: rx,
    generator_verified: true, linked: true, artifacts_checked: true, simulated_boot: false,
    hardware_verified: false, flashed: false, deployable: false,
    flash_bytes: command.command.flash_bytes, ram_data_bss_bytes: command.command.ram_data_bss_bytes,
    warnings: command.warnings, offline_catalog_errors: command.offline_catalog_errors,
  };
}

export function linuxRunner(root) {
  const unavailable = () => new Error('请指定已安装锁定版本 CubeMX、JRE 和 H7 软件包的本机 Linux 目录');
  if (process.platform !== 'linux' || process.arch !== 'x64' || typeof root !== 'string' || !root.trim()) {
    throw unavailable();
  }
  const location = resolve(root);
  try {
    if (realpathSync(location) !== location || !/^[/A-Za-z0-9_.+-]+$/.test(location)) throw unavailable();
    for (const path of ['CubeMX-6.18.1/MX/STM32CubeMX', 'CubeMX-6.18.1/MX/jre/bin/java',
      'STM32Cube_FW_H7_V1.13.1/LICENSE.md']) {
      const file = join(location, path);
      if (!lstatSync(file).isFile() || realpathSync(file) !== file) throw unavailable();
    }
  } catch { throw unavailable(); }
  // CLI scripts verify tool, template, vendor and configuration digests.
  // Both subprocesses receive only a server-selected directory, a validated
  // stream integer and server-generated IDs. No shell or caller environment.
  return async (jobId, baseline, phase, signal) => {
    const rx = baseline.settings.rx_stream;
    if (!eligibleBaseline(baseline) || !/^[a-f0-9-]{36}$/.test(jobId)) throw code('INVALID_BUILD');
    if (signal.aborted) throw code('STOPPED');
    const exit = await new Promise(resolveExit => {
      const args = ['-I','-B',program,location,String(rx),jobId,String(process.pid)];
      const child = spawn('/usr/bin/python3', args, {
        cwd: repo, env: { PATH: '/usr/bin:/bin', LANG: 'C.UTF-8' }, stdio: ['ignore', 'pipe', 'ignore'],
      });
      const abort = () => child.kill('SIGTERM');
      signal.addEventListener('abort', abort, { once: true });
      let message = '';
      child.stdout.setEncoding('utf8');
      child.stdout.on('data', data => {
        message = (message + data).slice(-64);
        if (message.includes('linking\n')) phase('linking');
        else if (message.includes('generating\n')) phase('generating');
      });
      child.on('error', () => resolveExit(70));
      child.on('close', status => {
        signal.removeEventListener('abort', abort);
        resolveExit(status);
      });
    });
    if (signal.aborted || exit === 130) throw code('STOPPED');
    if (exit !== 0) throw code(({ 73: 'LOW_SPACE', 75: 'BUSY', 124: 'TIMEOUT' })[exit] ?? 'TOOL_FAILED');
    phase('checking');
    return compareBuild(join(repo, 'build', 'webui-cube-' + jobId), baseline);
  };
}
