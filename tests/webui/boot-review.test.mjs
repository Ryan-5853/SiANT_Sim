import assert from 'node:assert/strict';
import test from 'node:test';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync, symlinkSync, unlinkSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { verifyBootReview, verifyLinkRegions } from '../../apps/manager/boot-review.mjs';
import { openFeedback } from '../../apps/manager/feedback.mjs';
import { inDirectory } from '../../apps/manager/report-files.mjs';
import { capture, open } from './browser-harness.mjs';
import { sha } from './feedback-fixture.mjs';

test('test image layout keeps the vector gap, four-byte return slot, stack and physical limits distinct', () => {
  const edge = { rx: 0, elf_sha256: sha('synthetic'), model_return_reserved: 4, regions: {} };
  const row = { rx: 0, elf_sha256: edge.elf_sha256, regions: {} };
  for (const [name,base,capacity,used] of [
    ['TABLE',0x08000000,1024,512], ['FLASH',0x08000400,523264,8192], ['DTCM',0x20000000,98304,98304],
    ['SYS',0x20018000,16384,4096], ['STACK',0x2001c000,16384,16384],
    ['AXI',0x24000000,327680,300000], ['DMA',0x30004000,16384,2048],
  ]) {
    const free = capacity - used;
    edge.regions[name] = { base, capacity, used, safe_added: free - (name === 'FLASH' ? 4 : 0),
      rejected_added: free + 1 };
    row.regions[name] = { start: base, end: base + capacity, used, free };
  }
  row.flash = { mapping_sha256: sha('map'), payload: 8704, high_water: 9216, vector_gap: 512,
    end: 0x08002400, tail: 515072, usable_tail: 515068, return_slot: 4 };
  assert.deepEqual(verifyLinkRegions(edge, row), edge.regions);
  for (const edit of [
    e => e.rx = 2, e => e.elf_sha256 = sha('other'), e => e.model_return_reserved = 0,
    e => e.regions.FLASH.safe_added += 4, e => e.regions.FLASH.rejected_added -= 4,
    e => e.regions.TABLE.capacity++, e => e.regions.STACK.used--, e => delete e.regions.DMA,
    (_,r) => r.flash.high_water = r.flash.payload, (_,r) => r.flash.tail += r.flash.vector_gap,
    (_,r) => r.flash.usable_tail += 4, (_,r) => r.regions.SYS.end++, (_,r) => r.regions.AXI.free--,
  ]) {
    const pair = structuredClone([edge,row]);
    edit(...pair);
    assert.throws(() => verifyLinkRegions(...pair), /启动归档/, edit.toString());
  }
});

const archive = process.env.SIANT_WEBUI_FEEDBACK;

if (archive && existsSync(join(archive, '5fe02d5/edges.json'))) {
  test('boot evidence binds all ten original files, model, route, reset flow, counters and observed writes', t => {
    const { cases, index, boot } = openFeedback(archive);
    assert.equal(index.boot_review.sha256, sha(JSON.stringify(boot)));
    const build = fileURLToPath(new URL('../../build/', import.meta.url));
    mkdirSync(build, { recursive: true });
    const root = mkdtempSync(join(build, 'siant-boot-'));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const pins = {}, docs = {};
    const get = path => readFileSync(join(archive, '5fe02d5', path));
    const write = (path, bytes) => writeFileSync(join(root, path), bytes);
    const verify = () => inDirectory(root, fd => verifyBootReview(fd, cases, pins));
    write('edges.json', get('edges.json'));
    pins.edges = sha(get('edges.json'));
    for (const name of ['tiny','smol0','smol2']) {
      mkdirSync(join(root, name));
      for (const file of ['summary.json','evidence.json','checkpoints.bin']) {
        const path = name + '/' + file;
        write(path, get(path));
      }
      pins[name] = sha(get(name + '/summary.json'));
      docs[name] = JSON.parse(get(name + '/evidence.json'));
    }
    const valid = verify();
    assert.deepEqual(valid.view, boot);
    assert.deepEqual(valid.view.runs.map(r => r.mcu_frames), [734,734,3065,3065]);
    assert.deepEqual(valid.view.runs.map(r => r.generated_ids), [[7,18,18],[7,18,18],[],[]]);
    for (const path of ['edges.json','tiny/summary.json','smol0/evidence.json','smol2/checkpoints.bin']) {
      const file = join(root, path);
      const bytes = get(path);
      bytes[0] ^= 1;
      write(path, bytes);
      assert.throws(verify);
      unlinkSync(file);
      assert.throws(verify);
      symlinkSync(join(archive, '5fe02d5', path), file);
      assert.throws(verify);
      unlinkSync(file);
      write(path, get(path));
    }
    for (const [name, edit] of [
      ['tiny', s => s.original_main = true], ['smol0', s => s.stack_worst_case = 1916],
      ['smol2', s => s.host_release_allowed = true], ['smol0', s => s.routes[0].generated_ids = [3427]],
      ['smol2', s => s.routes[0].rx = 0], ['tiny', s => s.routes.reverse()],
      ['tiny', s => s.routes[0].deepest_stores.pop()], ['smol0', s => s.routes[0].kernels[0]++],
      ['tiny', (_,d) => d.linux.archived_images_executed = true],
      ['tiny', (_,d) => d.routes[1].sections['.axi_pool'].bytes++],
      ['smol2', (_,d) => d.routes[0].sections['.stack'].base--],
      ['smol0', (_,d) => d.routes[0].sections['.dma_tx'].noload = false],
      ['tiny', (_,d) => d.routes[0].audit.startup._sidata++],
      ['smol0', (_,d) => d.routes[0].result.arm.observations.cpu_model = 0],
      ['tiny', (_,d) => d.routes[0].result.arm.hal19.nodes[0].boot.input_words[0] = 1],
      ['tiny', (_,d) => d.routes[0].result.arm.hal19.nodes[1].memory.exception_stacking = true],
      ['smol2', (_,d) => d.routes[0].result.arm.observations.hal19.nodes[1].memory.store_trace.min_traced_depth = 1],
      ['smol2', (_,d) => d.routes[0].audit.insertion.addition = 'other'],
      ['smol0', (_,d) => d.routes[0].result.c.steps[0].top1++],
      ['tiny', (_,d) => d.routes[0].files['fixtures/port.elf'] = d.routes[1].elf_sha256],
    ]) {
      // Rebind local copies so these checks exercise semantic contradictions independently of the pins.
      const file = name + '/summary.json', proof = name + '/evidence.json';
      const summary = JSON.parse(get(file)), data = structuredClone(docs[name]);
      edit(summary, data);
      const bytes = JSON.stringify(data);
      write(proof, bytes);
      summary.evidence_sha256 = sha(bytes);
      write(file, JSON.stringify(summary));
      pins[name] = sha(JSON.stringify(summary));
      assert.throws(verify, /启动归档/, edit.toString());
      write(proof, get(proof));
      write(file, get(file));
      pins[name] = sha(get(file));
    }
    assert.deepEqual(verify(), valid);
  });

  test('published boot reports show test-only M7 execution, ELF limits and distinct generation scopes',
    { timeout: 35000 }, async t => {
      const { page, base } = await open(t, 1440, 960, undefined, '#/feedback', { feedback: archive });
      const url = base + '/api/v1/feedback/boot';
      const index = await (await fetch(base + '/api/v1/feedback')).json();
      const text = await (await fetch(url)).text();
      assert.equal(sha(text), index.boot_review.sha256);
      assert.ok(Buffer.byteLength(text) < 8192);
      assert.doesNotMatch(text, /\/home\/|\.bin|\.json|linked_objects|\.elf|boot_model|input_words/);
      assert.equal((await fetch(url + '?rx=0')).status, 400);
      assert.equal((await fetch(url, { method: 'POST', headers: { Origin: base } })).status, 404);
      const [rx0,rx2] = JSON.parse(text).routes.map(r => r.elf_sha256);
      assert.notEqual(rx0, rx2);
      const opener = page.locator('#open-boot');
      const dialog = page.locator('#boot-review');
      const panel = dialog.locator('.boot-panel');
      await opener.press('Enter');
      await panel.waitFor();
      const fits = () => dialog.evaluate(d => [d, ...d.querySelectorAll('.boot-panel, .boot-filters, .boot-pages')]
        .every(el => el.scrollWidth <= el.clientWidth));
      assert.match(await dialog.innerText(), /M7 软件模型 · 未接实板[\s\S]*5 步，生成 3 个词元[\s\S]*1,892/);
      await capture(page, 'boot-tiny');
      const choose = label => dialog.getByRole('radio', { name: label }).check();
      await dialog.getByRole('radio', { name: /Tiny/ }).press('ArrowRight');
      await choose('RX2');
      assert.match(await panel.innerText(), /仅首个提示输入，未生成[\s\S]*504[\s\S]*3427[\s\S]*23,707[\s\S]*1,916/);
      await capture(page, 'boot-smol');
      for (const width of [1440,390,320]) {
        await page.setViewportSize({ width, height: width === 1440 ? 960 : 844 });
        assert.ok(await fits());
        if (width < 600) await capture(page, 'boot-smol-' + width);
        await choose('内存边界');
        assert.match(await panel.innerText(), /42,312[\s\S]*42,620[\s\S]*481,664[\s\S]*308[\s\S]*481,665[\s\S]*481,669/);
        assert.equal(await panel.locator('table').first().locator('tbody tr').count(), 7);
        assert.ok(await fits());
        await capture(page, 'boot-layout-' + width);
        await panel.locator('summary').press('Enter');
        assert.match(await panel.innerText(), /0x08000000[\s\S]*0x08080000/);
        assert.ok(await fits());
        await choose('核查依据');
        assert.ok((await panel.innerText()).includes(rx2));
        assert.match(await panel.innerText(), /OCTOSPI1 内核时钟 260 MHz[^。]+65 MHz/);
        await choose('RX0');
        assert.ok((await panel.innerText()).includes(rx0));
        assert.ok(!(await panel.innerText()).includes(rx2));
        if (width !== 320) await capture(page, 'boot-sources-' + width);
        assert.ok(await fits());
        await choose('RX2');
        await choose('启动记录');
      }
      await page.keyboard.press('Escape');
      await dialog.waitFor({ state: 'detached' });
      assert.ok(await opener.evaluate(n => n === document.activeElement));
      assert.equal(await page.locator('#feedback-case').inputValue(), 'canonical-f32');
    });

  test('boot modal drops late, offline or changed responses and releases the entry on legacy reread',
    { timeout: 30000 }, async t => {
      const { page, service } = await open(t, 390, 844, undefined, '#/feedback', { feedback: archive });
      const btn = page.locator('#open-boot'), dialog = page.locator('#boot-review');
      const close = async () => {
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'detached' });
      };
      const { index, boot } = openFeedback(archive);
      const delayed = Promise.withResolvers();
      let query = 0;
      await page.route('**/api/v1/feedback/boot', route => {
        query++;
        if (query === 1) return delayed.resolve(route);
        if (query === 2) return route.fulfill({ json: { ...boot, hardware_verified: true } });
        return route.continue();
      });
      await btn.click();
      const first = await delayed.promise;
      await page.evaluate(() => window.dispatchEvent(new Event('offline')));
      await dialog.getByText(/启动记录未核验/).waitFor();
      await close();
      await btn.click();
      await dialog.getByText(/启动记录未核验/).waitFor();
      await first.fulfill({ json: boot });
      await (await first.request().response()).finished();
      assert.equal(await dialog.locator('table').count(), 0);
      await close();
      await btn.click();
      await dialog.locator('.boot-panel').waitFor();
      assert.equal(query, 3);
      await close();
      delete index.boot_review;
      await page.route('**/api/v1/feedback', route => route.fulfill({ json: index }));
      await page.click('#read-feedback');
      await page.locator('#connection.connected').waitFor();
      assert.ok(await btn.isHidden());
      assert.equal(service.cluster.jobs.length, 0);
    });
}
