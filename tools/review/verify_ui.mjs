// Exercise only the self-contained HTML delivered in this repository.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const pkg = process.env.SIANT_REVIEW_MANAGER || resolve(here, '../../apps/manager');
const { chromium } = createRequire(resolve(pkg, 'package.json'))('playwright');
const [file, shots] = process.argv.slice(2);
const source = pathToFileURL(resolve(file)).href;
const content = readFileSync(file, 'utf8');
const match = content.match(/<script type="application\/json" id="archive">(.+?)<\/script>/s);
assert.ok(match);
const data = JSON.parse(match[1]);
const sections = ['review','decoder','sampling','timing','gaps','kernels','ledger','quality','native','board'];

const browser = await chromium.launch({headless:true});
try {
  for (const width of [1440,390,320,768]) {
    const context = await browser.newContext({viewport:{width,height:width>800?950:844}, offline:true});
    const page = await context.newPage();
    const errors = [];
    page.setDefaultTimeout(5500);
    page.on('pageerror', err => errors.push(String(err.stack || err)));
    page.on('request', req => { if (!req.url().startsWith(source)) errors.push(req.url().slice(0,120)) });
    await page.goto(source);
    const noError = async () => {
      assert.equal(await page.locator('#error').isVisible(),false, JSON.stringify(errors));
      assert.deepEqual(errors,[]);
    };
    const layout = async (id) => {
      await noError();
      const result = await page.evaluate((expected)=>{
        const active=document.querySelector('section:not([hidden])');
        const text=active.innerText;
        const overflow=[...active.querySelectorAll('b,strong,h1,h2,h3,div,p,span,button,select,svg')].filter(el=>{
          const box=el.getBoundingClientRect();
          if (!box.width || el.closest('.tbl')) return false;
          return box.right>innerWidth+1 || box.left< -1;
        }).map(el=>[el.className?.baseVal || el.className,el.innerText?.slice(0,40)]);
        return {active:active.id,pages:document.querySelectorAll('section:not([hidden])').length,
                current:document.querySelector('nav [aria-current="page"]').hash,
                extra:document.documentElement.scrollWidth-innerWidth,
                wrong:text.match(/NaN|undefined|Infinity|\[object Object\]/g),overflow:overflow.slice(0,3)};
      },id);
      assert.deepEqual(result,{active:id,pages:1,current:'#'+id,extra:0,wrong:null,overflow:[]},width+' '+id+' '+JSON.stringify(result));
    };
    const nav = async id => {
      await page.locator('nav a[href="#'+id+'"]').click();
      await page.locator('#'+id+' h1').waitFor({state:'visible'});
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      await layout(id);
    };
    const choose = async (id,k)=>page.selectOption('#'+id,String(k));
    const contentOf = sel=>page.locator(sel).innerText();
    const go = async (name,p)=>{
      const field=page.locator('#'+name+'Num');
      await field.fill(String(p));await field.press('Tab');
      assert.equal(await page.inputValue('#'+name+'Range'),String(p));
    };
    await noError();
    assert.equal(await page.locator('nav a').count(),sections.length);
    for (const id of sections) {
      await nav(id);
      if (shots && [1440,390].includes(width) && ['kernels','ledger','review'].includes(id)) {
        await page.screenshot({path:resolve(shots,id+'-'+width+'.png')});
      }
    }
    await nav('kernels');
    for(const c of data.kernels.cases){
      await choose('kernelModel',c.key);
      for(const s of c.samples){
        const p=s.position;
        await page.locator('#kernels .grid2 button[data-query="'+p+'"]').click();
        assert.equal(await page.locator('#attentionRange').getAttribute('data-position'),String(p));
        assert.equal(await page.locator('#attentionBlocks tbody tr').count(),s.blocks.length);
        const coverage=await page.locator('#attentionRange .kvcell strong').allTextContents();
        assert.deepEqual(coverage,Array.from({length:4},(_,i)=>s.blocks[i]?s.blocks[i].count+' 行':'未读'));
        assert.match(await contentOf('#attentionRange'),new RegExp('可读 '+(p+1)+' 行'));
        assert.ok((await contentOf('#attentionError')).includes(s.direct_fp64.max_abs.toExponential(4)));
        assert.ok((await contentOf('#attentionError')).includes(s.relative_angle_fp64.max_abs.toExponential(4)));
        await layout('kernels');
      }
      for (const sample of c.layer.samples) {
        const p=sample.p;
        await page.locator('#residualCard [data-residual="'+p+'"]').click();
        assert.equal(await page.inputValue('#kernelsNum'),String(p));
        assert.equal(await page.locator('#layerTable tbody tr').count(),11);
        assert.ok((await contentOf('#layerRange')).includes('5,210,112'));
        assert.ok((await contentOf('#layerRange')).includes((304+9*Math.floor(p/128))+' 批'));
        assert.ok((await page.locator('#layerProof').textContent()).includes(sample.vectors.x[2]));
        assert.equal(await page.locator('#attentionError table').count(),[1,127,128,511].includes(p)?1:0);
      }
      await go('kernels',257);
      assert.equal(await page.locator('#layerTable table').count(),0);
      assert.ok((await contentOf('#layerTable')).includes('未保留单独分量'));
      await layout('kernels');
      assert.equal(c.queries.length,512);
      for(const p of [0,3,126,129,255,256,383,384,510]){
        await go('kernels',p);
        const [batches,states,digest]=c.queries[p];
        assert.equal(await page.locator('#attentionBlocks tbody tr').count(),1+Math.floor(p/128));
        assert.equal(await page.locator('#attentionError table').count(),0);
        assert.ok((await contentOf('#attentionError')).includes('该位置没有双精度复算数据'));
        assert.ok((await contentOf('#kernelFacts')).includes(states+' 份头状态，'+batches+' 批'));
        assert.ok((await contentOf('#kernelFacts')).includes('1,972,736 项'));
        assert.ok((await page.locator('#kernelProof').textContent()).includes(digest));
        assert.deepEqual(await page.locator('#attentionRange .kvcell strong').allTextContents(),
          [0,128,256,384].map(start=>start<=p?Math.min(128,p+1-start)+' 行':'未读'));
        await layout('kernels');
      }
      await page.locator('#kernelsRange').press('End');
      assert.equal(await page.inputValue('#kernelsNum'),'511');
      assert.ok(await page.locator('#kernels [data-step="1"]').isDisabled());
      assert.equal(await page.locator('#attentionError tbody tr').count(),2);
      await page.locator('#kernelsRange').press('Home');
      assert.equal(await page.inputValue('#kernelsNum'),'0');
      assert.ok(await page.locator('#kernels [data-step="-1"]').isDisabled());
    }
    await page.locator('#layerProof summary').click();
    await page.locator('#kernelProof summary').click();
    await go('kernels',1);
    assert.equal(await page.locator('#kernelProof details[open]').count(),1);
    assert.equal(await page.locator('#layerProof details[open]').count(),1);
    await layout('kernels');
    await nav('ledger');
    for (const key of data.keys){
      await choose('ledgerModel',key);
      for(const r of data.ledger.cases.filter(r=>r.key===key)){
        await page.locator('button[data-case-mode="'+r.mode+'"]').click();
        assert.equal(await page.inputValue('#ledgerMode'),r.mode);
        assert.equal(await page.locator('#ledgerSteps button').count(),r.ids.length);
        const positions=width===1440 ? r.ids.map((_,i)=>i) : [0,r.ids.length-1];
        for(const p of positions){
          await page.locator('button[data-ledger-step="'+p+'"]').click();
          assert.equal(await page.locator('#ledgerDetail > .proof .digest').textContent(),r.positions[p][3]);
          assert.equal(await page.locator('#ledgerDetail').getAttribute('data-step'),String(p));
        }
        await layout('ledger');
      }
    }
    await page.locator('#ledgerDetail summary').click();
    await layout('ledger');
    await nav('sampling');
    for (const [i,c] of data.sampling.cases.entries()){
      await choose('samplingCase',i);
      assert.deepEqual(await page.locator('#tokens strong').allTextContents(),
        [...c.prompt,...c.forced,...c.chosen].map(String));
      await layout('sampling');
    }
    await page.locator('button[data-sample="0"]').click();
    assert.equal(await page.inputValue('#samplingCase'),'0');
    await nav('gaps');
    for(const v of data.gaps.views) {
      await choose('gapFmt',v.fmt);await choose('gapRate',v.speed);
      for (const n of [16,512]){
        await choose('gapSize',n);
        const expected=n===16?v.short:v.long;
        assert.equal(await page.locator('[data-gap]').count(),expected.length);
        for(const i of (width===1440 ? expected.map((_,n)=>n) : [0,expected.length-1])){
          await page.locator('button[data-gap="'+i+'"]').click();
          const out=await contentOf('#gapStats');
          assert.ok(out.includes((Math.abs(expected[i].delta)/1e6).toFixed(6)),out);
        }
        await layout('gaps');
      }
    }
    await nav('quality');
    for(const split of ['samples','holdout']){
      await choose('splitSelect',split);
      for (const v of ['row4','channel4','channel8']){
        await choose('variantSelect',v);
        const entries=data.quality.splits[split].rows;
        assert.equal(await page.locator('#sampleList button').count(),entries.length);
        for(const i of (width===1440 ? entries.map((_,n)=>n) : [0,entries.length-1])){
          await page.locator('button[data-sentence="'+i+'"]').click();
          assert.equal(await page.locator('.quality-text').textContent(),entries[i].text);
        }
        await layout('quality');
      }
    }
    await page.locator('#qualityRows [data-route]').first().click();
    await page.locator('#decoder h1').waitFor({state:'visible'});
    for (const key of data.keys) {
      await choose('modelKey',key);
      const cpu=data.ordered.cases[key];
      assert.equal(await page.locator('#orderedCase').isVisible(),Boolean(cpu));
      if(cpu){
        assert.ok((await contentOf('#orderedAudit')).includes('75,300,864'));
        if(key==='canonical-f32'){
          assert.equal(cpu.arm,null);
          const scope=await contentOf('#orderedAudit');
          assert.ok(scope.includes('52 段') && scope.includes('548') && scope.includes('没有整程记录'));
          assert.equal(data.ordered.f32_segments.length,52);
        }else assert.ok((await contentOf('#orderedAudit')).includes(cpu.arm+' / 512'));
        for(const n of [29,0,12]){
          await choose('orderedLayer',String(n));
          const panel=await contentOf('#orderedLayers');
          for(const name of ['h','x'])assert.ok(panel.includes(cpu.layers[n][name]));
        }
        await page.locator('#orderedSources summary').click();
        assert.ok((await contentOf('#orderedSources')).includes(cpu.kv));
        await layout('decoder');
        await page.locator('#orderedSources summary').click();
      }else{
        assert.equal(await page.locator('#orderedLayers').textContent(),'');
      }
      for (const schedule of ['paired','pipeline']) {
        await choose('schedule',schedule);
        for (const p of [0,128,511]) await go('decoder',p);
        if(key==='canonical-f32'){
          const segments=data.ordered.f32_segments.filter(q=>q.schedule===schedule);
          const positions=[...new Set(segments.map(q=>q.first))];
          for(const pos of positions){
            await go('decoder',pos);
            const body=await page.locator('#decoderProof').textContent();
            for(const part of segments.filter(q=>q.first<=pos&&q.last>=pos)){
              for(const k of ['report_sha256','kv_sha256','residual_pairs_sha256','checkpoints_sha256'])
                assert.ok(body.includes(part[k]),k+' '+schedule+' at '+pos);
            }
          }
          if(schedule==='pipeline'){
            await go('decoder',64);
            assert.ok(!(await page.locator('#decoderProof').textContent()).includes('30 层残差'));
          }
        }
        await layout('decoder');
      }
    }
    await nav('timing');
    for(const speed of [52,64]) {
      await choose('speed',speed);
      for(const key of data.keys.slice(0,3)) {
        await choose('timingKey',key);
        for(const p of [0,511]) await go('timing',p);
        await layout('timing');
      }
    }
    await nav('native');
    for (const p of [0,37,511]){
      await go('native',p);
      await layout('native');
    }
    await page.locator('button[data-nav="next"]').click();
    await noError();
    await page.reload();
    await layout('native');
    await nav('board');
    await page.locator('#board details').last().locator('summary').click();
    await layout('board');
    await noError();
    console.log(width,'OK',data.runtime.length,'HAL sessions and segments');
    await context.close();
  }
} finally {
  await browser.close();
}
