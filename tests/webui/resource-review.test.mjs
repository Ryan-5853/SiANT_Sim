import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, cpSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import { loadResourceReview, resourceView, reviewStage } from '../../apps/manager/resource-review.mjs';
import { imageLayout } from '../../apps/manager/resource-memory.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { open, capture } from './browser-harness.mjs';

// The small in-memory board and link map are only for negative tests.
// Neither is written to the release bundle or presented as an actual capture.
function syntheticBoard() {
  const dma = Object.fromEntries(Array.from({length:16},(_,i) => [i,{ CR:0,FCR:0,M0AR:0,M1AR:0,
    MUX:i === 0 ? 45 : i === 1 ? 46 : 0,NDTR:0,PAR:0 }]));
  const gpio = Object.fromEntries([...'ABCDEFG'].map(port => [port,{ MODER:0, AFRL:0, AFRH:0 }]));
  gpio.D = { MODER:0xa0000, AFRH:0x77, AFRL:0 };
  const irq = { vtor:0x08000000, primask:0, faultmask:0, basepri:0, priority:{11:80,12:80,39:80},
    writes:[{ address:0xe000e100,mask:6144 },{ address:0xe000e104,mask:128 }] };
  const boot = { gpio, dma, irq, uart:{ BRR:40,CR1:13,CR2:0,CR3:0,PRESC:0 } };
  const obs = { image:'boards-rx0', stage:'boot', captured_ports:'ABCDEFG',
    assignments:{ PD8:'USART3_TX',PD9:'USART3_RX' }, requests:{ 0:45,1:46 },
    rejected:{ idle_alias:14,request_bit7:2,sync:2,uart_extra:4,uart_missing:2,ospi_extra:61 } };
  const pins = [{pin:'PD8',af:7,signal:'USART3_TX'},{pin:'PD9',af:7,signal:'USART3_RX'},
    {pin:'PB10',af:7,signal:'USART3_TX'},{pin:'PB10',af:9,signal:'OCTOSPIM_P1_NCS'}];
  return { image:{ name:'boards-rx0',kind:'boards',rx:0,states:{boot} }, boot,obs,pins };
}

test('resource review decodes captured MODER, AFR and the entire request ID even on idle streams', () => {
  const run = ({ image,obs,pins }) => reviewStage(image,'boot',obs,pins);
  const boot = run(syntheticBoard());
  assert.deepEqual([boot.receive.request,boot.send.request,boot.send.active],[45,46,false]);
  for (const mutate of [
    b => { b.boot.gpio.D.MODER = 0; },
    b => { b.boot.gpio.D.AFRH ^= 1; },
    b => { b.boot.gpio.B.MODER |= 2 << 20; b.boot.gpio.B.AFRH |= 9 << 8; },
    b => { delete b.boot.gpio.F; },
    b => { b.boot.dma[0].MUX |= 128; },
    b => { b.boot.dma[1].MUX |= 65536; },
    b => { b.boot.dma[5].MUX = 46; },
    b => { b.boot.dma[15].CR |= 1; },
    b => { b.boot.irq.priority[39] = 0; },
    b => { b.boot.uart.CR3 |= 64; },
    b => { b.obs.assignments.PB10 = 'USART3_TX'; },
    b => { b.obs.rejected.idle_alias--; },
  ]) {
    const b = syntheticBoard();
    mutate(b);
    assert.throws(() => run(b), /无效/);
  }
});

function syntheticElf() {
  const flash = 0x08000000, ram = 0x20000000;
  const row = { profile:'boards', entry:flash+717, rejected:{}, sections:{}, loads:{}, bounds:{
    axi_tail:null, dma_tail:null, code:flash+716, data_bytes:16, data_lma:flash+832,
    data_vma:ram, zero_start:ram+16, zero_end:ram+116, bss_alignment_gap:0,
    heap_alignment_gap:4, heap_bytes:512, stack_bottom:ram+130048, stack_bytes:1024, dtcm_free:129416,
    flash_end:flash+848, flash_tail:524288-848, return_slot:0, usable_tail:524288-848,
  } };
  function section(name,base,bytes,load) {
    row.sections[name] = { base,bytes,type:load ? 1 : 8,flags:2,alignment:4 };
    if (load) row.loads[name] = load;
  }
  let cursor = flash;
  for (const [name,bytes] of Object.entries({'.isr_vector':716,'.text':64,'.rodata':36,
    '.ARM':8,'.init_array':4,'.fini_array':4})) {
    section(name,cursor,bytes,cursor);
    cursor += bytes;
  }
  section('.data',ram,16,cursor);
  section('.bss',ram+16,100);
  section('._user_heap_stack',ram+116,1540);
  return row;
}

test('ELF limits derive usable space from addresses, reserved heap, stack, gaps and load addresses', () => {
  const checked = imageLayout(syntheticElf());
  assert.equal(checked.sections.length,9);
  assert.equal(checked.bounds.dtcm_free,129416);
  assert.equal(checked.bounds.heap_alignment_gap,4);
  assert.equal(checked.bounds.axi_tail,null);
  for (const mutate of [
    r => { r.bounds.dtcm_free += 4; },
    r => { r.bounds.stack_bytes++; },
    r => { r.bounds.dma_tail = 0; },
    r => { r.bounds.usable_tail++; },
    r => { r.loads['.data']--; },
    r => { r.sections['.data'].base++; },
    r => { r.sections['.bss'].base -= 4; },
    r => { r.sections['.text'].bytes += 4; },
    r => { r.sections['._user_heap_stack'].bytes -= 4; },
    r => { r.entry = 0x08000000; },
  ]) {
    const value = syntheticElf();
    mutate(value);
    assert.throws(() => imageLayout(value), /无效/);
  }
});

function scratch(t) {
  const path = mkdtempSync(fileURLToPath(new URL('./test-results/rr-',import.meta.url)));
  t.after(() => rmSync(path,{recursive:true,force:true}));
  return path;
}

test('missing resource option preserves older API and an unregistered bundle cannot supply trust', async t => {
  assert.equal(loadResourceReview(undefined,{}),null);
  const path = scratch(t);
  writeFileSync(join(path,'index.json'),'{"schema":"siant.h723.resources.v1","hardware_observed":true}');
  assert.throws(() => loadResourceReview(path,{}), /无效/);
  const service = createManager({tickMs:0});
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base+'/api/v1/firmware/cubemx-';
  const legacy = await (await fetch(url+'report')).json();
  assert.equal(legacy.available,false);
  assert.equal(Object.hasOwn(legacy,'resource_index_sha256'),false);
  assert.equal((await fetch(url+'resources')).status,404);
  assert.equal((await fetch(url+'resources?path=abc')).status,400);
});

const directory = process.env.SIANT_WEBUI_CUBE_RESOURCES;
const cubeReport = process.env.SIANT_WEBUI_SUITE;

if (directory) {
  const read = file => JSON.parse(readFileSync(join(directory,file),'utf8'));
  const stamp = createHash('sha256').update(readFileSync(join(directory,'index.json'))).digest('hex');
  const data = [read('index.json'),stamp,read('routes/summary.json'),read('routes/snapshots.json'),
    read('routes/exact.json'),read('memory/summary.json'),read('memory/evidence.json')];
  const archive = loadCubeReport(cubeReport);
  const endpoint = '/api/v1/firmware/cubemx-resources';

  test('registered package binds 8 rebuilt projects but keeps 4 native routes and 2 temporary ELFs separate', t => {
    const independent = loadResourceReview(directory, loadCubeReport());
    assert.equal(independent.suite_bound,false);
    const review = loadResourceReview(directory,archive);
    assert.equal(review.suite_bound,Boolean(cubeReport));
    assert.equal(review.index_sha256,stamp);
    assert.equal(review.hardware_observed,false);
    assert.equal(review.physical_protocol,null);
    assert.equal(review.stack_peak_bytes,null);
    assert.equal(review.rows.length,12);
    assert.equal(Object.keys(review.memory).length,10);
    assert.equal(review.rows.filter(r => review.memory[r.name]).length,8);
    assert.equal(review.rows.reduce((n,r) => n+r.stages.length,0),36);
    assert.equal(review.pins.length,67);
    assert.equal(new Set(review.pins.map(p => p.pin)).size,58);
    assert.equal(Object.values(review.rejected).reduce((a,b) => a+b),2644);
    assert.equal(review.counts.sections,116);
    assert.equal(review.memory['auto-rx0'].bounds.usable_tail,481664);
    assert.equal(review.memory['auto-rx2'].bounds.return_slot,4);
    assert.equal(review.memory['ram-rx2'].bounds.dtcm_free,11424);
    assert.equal(review.memory['boards-rx2'].bounds.dma_tail,null);
    const bad = scratch(t);
    for (const file of ['index.json',...Object.keys(read('index.json').files)]) {
      cpSync(join(directory,file),join(bad,file));
    }
    for (const file of ['index.json',...Object.keys(read('index.json').files)]) {
      appendFileSync(join(bad,file),' ');
      assert.throws(() => loadResourceReview(bad,archive), /无效/);
      cpSync(join(directory,file),join(bad,file));
    }
    rmSync(join(bad,'memory/evidence.json'));
    assert.throws(() => loadResourceReview(bad,archive), /无效/);
    symlinkSync(join(directory,'memory/evidence.json'), join(bad,'memory/evidence.json'));
    assert.throws(() => loadResourceReview(bad,archive), /无效/);
    assert.throws(() => loadResourceReview(directory,{available:true,acceptance_sha256:'9'.repeat(64)}), /无效/);
    if (cubeReport) {
      const wrong = structuredClone(archive);
      wrong.groups.commands[0].command.bin_sha256 = '0'.repeat(64);
      assert.throws(() => loadResourceReview(directory,wrong), /无效/);
    }
  });

  test('independent checks detect internally inconsistent stage, pin, package, DMA, section and scope claims', () => {
    for (const mutate of [
      a => { a[3].hardware_verified = true; },
      a => { a[3].images[1].name = a[3].images[0].name; },
      a => { a[3].images[0].states.transmitting.dma[1].NDTR--; },
      a => { a[3].images[0].states.boot.dma[2].MUX = 45; },
      a => { a[3].images[4].states.transmitting = a[3].images[0].states.transmitting; },
      a => { a[4].observations[1].stage = 'boot'; },
      a => { a[4].pins[0].package_pin = a[4].pins[1].package_pin; },
      a => { a[4].observations[0].assignments.PB10 = 'USART3_TX'; },
      a => { a[4].request_mask = 127; },
      a => { a[4].hardware_verified = true; },
      a => { a[4].rejected.idle_alias++; },
      a => { a[5].stack_peak_bytes = 4096; },
      a => { a[6].exec_on_target = true; },
      a => { a[6].rows['boards/hal-tick-rx2'].rebuilt['SiANT_H723ZE.bin'] = a[3].images[0].sha256; },
      a => { a[6].rows['auto-rx0'].link_rejections.SYS.added--; },
      a => { a[6].rows['auto-rx2'].sections['.data'].base++; },
      a => { a[5].bounds['auto-rx2'].return_slot = a[6].rows['auto-rx2'].bounds.return_slot = 0; },
      a => { a[6].linux.acceptance_sha256 = '0'.repeat(64); },
    ]) {
      const copy = structuredClone(data);
      mutate(copy);
      assert.throws(() => resourceView(...copy,archive), /无效/, String(mutate));
    }
  });

  test('desktop and narrow FW4 resource lookup separates captured, absent and competing muxes without touching targets',
    {timeout:40000}, async t => {
      const {page,base,service} = await open(t,1440,1080,undefined,'',{cubeReport,cubeResources:directory,tickMs:0});
      const get = selector => page.locator(selector);
      const modal = get('#configuration');
      const top = () => modal.evaluate(e => {e.scrollTop=0;});
      const fits = () => modal.evaluate(e => e.scrollWidth <= e.clientWidth);
      const matches = (s,hasText) => get(s).filter({hasText}).waitFor();
      const res = await fetch(base+endpoint);
      const body = await res.text();
      assert.equal(res.status,200);
      assert.ok(body.length < 45000 && !body.includes('runtime_files') && !body.includes('insertion') &&
        !body.includes('MODER') && !body.includes('/home/'));
      assert.equal((await fetch(base+endpoint+'?image=auto-rx2')).status,400);
      assert.equal(JSON.parse(body).service_id,service.cluster.serviceId);
      const cursor = service.cluster.cursor;
      await get('#open-configuration').click();
      await get('#cube-tab').click();
      if (cubeReport) await get('#rr-review').click();
      const image = get('#rr-image'), pin = get('#rr-pin'), stage = get('#rr-stage'), search = get('#rr-search');
      await pin.waitFor();
      assert.equal(await image.locator('option').count(),14);
      assert.equal(await pin.locator('option').count(),58);
      await search.fill('pb10');
      await matches('.rr-pin-result','同一针脚的复用互斥');
      await matches('.rr-pin-result','USART3_TX');
      await matches('.rr-pin-result','OCTOSPIM_P1_NCS');
      await stage.focus();
      await page.keyboard.press('ArrowDown');
      assert.equal(await stage.inputValue(),'transmitting');
      await matches('.rr-phase tbody tr:last-child','使能');
      await top();
      await capture(page,'fw4-resource-pins');
      await page.keyboard.press('ArrowDown');
      assert.equal(await stage.inputValue(),'dma_complete');
      await matches('.rr-phase tbody tr:last-child','关闭');
      await search.fill('not-a-pin');
      await matches('.rr-pin-result','没有匹配');
      assert.equal(await pin.isDisabled(),true);
      await search.fill('P1_NCS');
      assert.ok(await pin.locator('option').count() >= 2);
      await image.selectOption('native-ram-rx2');
      assert.equal(await get('#rr-layout').isDisabled(),true);
      await pin.selectOption('PE2');
      await matches('.rr-pin-result','端口未采集');
      await image.selectOption('ospi-rx2');
      await matches('.rr-pin-result','归档已选');
      assert.equal(await stage.isDisabled(),true);
      assert.equal(await get('.rr-active button').count(),12);
      await page.setViewportSize({width:390,height:844});
      await pin.scrollIntoViewIfNeeded();
      assert.ok(await fits());
      await capture(page,'fw4-resource-mobile-pin');
      await get('.rr-active button').filter({hasText:'PG6'}).click();
      assert.equal(await pin.inputValue(),'PG6');
      await image.selectOption('auto-rx0');
      assert.equal(await get('#rr-mux').isDisabled(),true);
      await matches('.rr-memory','481,664 B');
      await matches('.rr-memory','4 B 的临时返回槽');
      await matches('.rr-memory','栈峰值未知');
      await top();
      await capture(page,'fw4-resource-mobile-layout');
      await page.setViewportSize({width:320,height:720});
      await get('.rr-memory details:last-child summary').click();
      assert.ok(await fits());
      await image.selectOption('commands-rx0');
      await matches('.rr-memory','11,936 B');
      assert.equal(await get('.rr-memory tbody tr').count(),14);
      await page.setViewportSize({width:1440,height:1080});
      await top();
      await capture(page,'fw4-resource-layout');
      await get('#rr-project').click();
      assert.equal(await image.isVisible(),false);
      await get('#rr-review').click();
      await image.waitFor();
      assert.equal(service.cluster.cursor,cursor);
      assert.equal(service.cluster.jobs.length,0);
    });

  test('standalone resources refuse a failed reload, a mismatched source and late responses',
    {timeout:30000}, async t => {
      const {page,base} = await open(t,1280,960,undefined,'',{cubeResources:directory,tickMs:0});
      const get = selector => page.locator(selector);
      await get('#open-configuration').click();
      await get('#cube-tab').click();
      await get('#rr-image').waitFor();
      await get('.rr-view details:last-child > summary').last().click();
      await get('.rr-view').filter({hasText:'没有与另行提供的 Linux 套件关联'}).waitFor();
      const actual = await (await fetch(base+endpoint)).json();
      let next = {};
      await page.route('**'+endpoint,async route => {
        const reply = await next;
        await route.fulfill({ json:{ ...actual,...reply } });
      });
      for (const patch of [{hardware_verified:true},{ index_sha256:'f'.repeat(64) },
        {service_id:'changed'},{suite_bound:true}]) {
        next = patch;
        await get('#cube-reload').click();
        await get('#cube-content .rr-warning').filter({hasText:'无法关联'}).waitFor();
        assert.equal(await get('#rr-image').count(),0);
      }
      let release;
      next = new Promise(resolve => {release=resolve;});
      const requested = page.waitForRequest(r => r.url().endsWith(endpoint));
      await get('#rr-review').click();
      await requested;
      await get('#rr-project').click();
      const received = page.waitForResponse(r => r.url().endsWith(endpoint));
      release({});
      await (await received).finished();
      await get('#cube-content').filter({hasText:'未载入 Linux CubeMX 证据'}).waitFor();
      assert.equal(await get('#rr-image').count(),0);
      await get('#rr-review').click();
      await get('#rr-image').waitFor();
      await get('#native-tab').click();
      assert.equal(await get('#rr-image').count(),0);
    });
}
