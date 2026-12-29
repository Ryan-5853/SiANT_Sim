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
const sections = ['review','decoder','sampling','timing','gaps','kernels','ledger','quality','qwen','native','board'];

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
    await nav('qwen');
    const qAll=await page.evaluate(({lanes,wide})=>{
      const failures=[];
      const slider=document.querySelector('#qwenRange');
      const at=p=>{slider.value=String(p);slider.dispatchEvent(new Event('input',{bubbles:true}))};
      const pending=wide?Array.from({length:512},(_,i)=>i):[0,3,4,5,11,14,255,256,510,511];
      for(const p of pending){
        at(p);
        if(document.querySelector('#qwenNum').value!==String(p))failures.push(['number',p]);
        const badge=document.querySelector('#qStatus').textContent;
        if(!badge.includes(p<4?'提示前缀':p===511?'末词不回填':'首选回填'))failures.push(['status',p]);
        for(const [key,sequence] of Object.entries(lanes)){
          const el=document.querySelector('#qSteps [data-lane="'+key+'"]');
          const row=sequence.rows[p];
          const next=p===511?'不再输入':(p<4?'提示 ':'回填 ')+sequence.rows[p+1].token;
          const raw=el.textContent;
          if(!raw.includes(row.bits)||!raw.includes(row.sha)||!raw.includes(row.gap.toFixed(6)))failures.push([key,p,'digest']);
          for(const [name,value] of Object.entries({next,first:row.first,token:row.token})){
             if(el.querySelector('[data-q="'+name+'"]').textContent!==String(value))failures.push([key,p,name]);
          }
        }
        const current=[...document.querySelectorAll('#qBands button.active')];
        if(current.length!==2||current.some(el=>+el.dataset.block!==Math.floor(p/16)))failures.push(['band',p]);
      }
      const groups=[...document.querySelectorAll('#qBands .q-bars')];
      for(const [idx,key] of ['w8a8','w4a8'].entries()){
        const rows=lanes[key].rows;
        const bars=groups[idx].querySelectorAll('button');
        if(bars.length!==32)failures.push(['bars',key]);
        bars.forEach((b,i)=>{
          const start=Math.max(4,i*16);
          let best=start;
          for(let j=start+1;j<(i+1)*16;j++)if(rows[j].gap<rows[best].gap)best=j;
          if(+b.dataset.go!==best||+b.dataset.start!==i*16)failures.push([key,'min',i]);
        });
      }
      return failures.slice(0,4);
    },{lanes:data.qwen,wide:width===1440});
    assert.deepEqual(qAll,[]);
    for(const [key,n,last] of [['w8a8',8,760],['w4a8',11,6511]]){
      const q=data.qwen[key];
      assert.equal(q.period,n);assert.equal(q.unique_rows,512);assert.equal(q.last,last);
      assert.equal(q.checked,127139840);assert.equal(q.differing,0);
      assert.equal(q.resources.objects,607);assert.equal(q.first_sample,4);
      assert.equal(q.rows[511].first,last);
      for(let n=4;n<511;n++)assert.equal(q.rows[n].first,q.rows[n+1].token);
      for(const row of q.rows){
        const pair=Buffer.from(row.bits,'hex');
        assert.deepEqual(row.scores,[pair.readFloatLE(0),pair.readFloatLE(4)]);
        assert.equal(row.gap,row.scores[0]-row.scores[1]);
      }
    }
    assert.equal(await page.locator('#qwen .q-seq button').count(),19);
    await page.locator('#qBands .q-bars button').last().click();
    assert.equal(await page.inputValue('#qwenNum'),await page.locator('#qBands .q-bars button').last().getAttribute('data-go'));
    await go('qwen',4);
    await page.locator('#qwenRange').press('ArrowRight');
    assert.equal(await page.inputValue('#qwenNum'),'5');
    await page.locator('#qwen .q-seq button').first().click();
    assert.equal(await page.inputValue('#qwenNum'),'4');
    await page.locator('#qSteps details').first().locator('summary').click();
    await layout('qwen');
    await go('qwen',511);
    assert.equal(await page.locator('#qwen button[data-step="1"]').isDisabled(),true);
    await layout('qwen');
    console.log(width,'Qwen 512x2 scores, choices, feedback and resource scope OK');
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
    // Verify every lead from the top-view geometry, independent of its text label.
    const pinTest=await page.evaluate(()=>{
      const list=document.getElementById('pinList'), detail=document.getElementById('pinDetail');
      const map=document.getElementById('pinMap'), box=map.getBoundingClientRect();
      return [...list.options].map(option=>{
        list.value=option.value;
        list.dispatchEvent(new Event('change'));
        const pads=[...map.querySelectorAll('.pin-pad.selected')];
        if(pads.length!==1)throw Error('selected leads');
        const pad=pads[0], rect=pad.getBoundingClientRect();
        const x=(rect.x+rect.width/2-box.x)/box.width;
        const y=(rect.y+rect.height/2-box.y)/box.height;
        return {n:+pad.dataset.pad,x,y,big:document.getElementById('pinBig').textContent,
          part:document.getElementById('pinPart').textContent,
          values:[...detail.querySelectorAll('dd')].map(el=>el.textContent)};
      });
    });
    assert.equal(pinTest.length,144);
    for(const [i,item] of pinTest.entries()){
      const row=data.pins.rows[i], at=(i%36+.5)/36, side=Math.floor(i/36);
      assert.equal(item.n,i+1);
      assert.equal(item.big,String(i+1));
      assert.equal(item.part,row.pin);
      const t=(82+at*396)/560, edge=46/560;
      const [x,y]=[[edge,t],[t,1-edge],[1-edge,1-t],[1-t,edge]][side];
      assert.ok(Math.hypot(x-item.x,y-item.y)<.002,'lead '+item.n);
      const field=v=>v||(row.type==='I/O'?'未分配':'—');
      assert.deepEqual(item.values,[row.cube_name,field(row.signal),field(row.ospi_signal),row.af?'AF'+row.af:'—']);
    }
    const map=page.locator('#pinMap'), pins=page.locator('#pinList'), search=page.locator('#pinSearch');
    for (const n of [1,36,37,72,73,108,109,144]){
      await map.locator('[data-pad="'+n+'"]').click();
      assert.equal(await pins.inputValue(),String(n));
    }
    for(const [k,value] of [['Home',1],['ArrowRight',2],['PageUp',38],['End',144],['ArrowLeft',143]]){
      await map.press(k);
      assert.equal(await pins.inputValue(),String(value));
    }
    for (const [q,len,first] of [['#25',1,25],['121',1,121],['SWDIO',1,105],['af7',2,77],['IO0',1,80],['USART3',2,77]]){
      await search.fill(q);
      assert.equal(await pins.locator('option').count(),len,q);
      assert.equal(await pins.inputValue(),String(first));
    }
    await page.locator('#pinNext').click();
    assert.equal(await pins.inputValue(),'78');
    await page.locator('#pinPrev').click();
    assert.equal(await pins.inputValue(),'77');
    await choose('pinFilter','octal');
    assert.equal(await pins.isDisabled(),true);
    assert.equal(await map.locator('.selected').count(),0);
    assert.equal(await page.locator('#pinNext').isDisabled(),true);
    await layout('board');
    await search.fill('');
    for(const [k,n] of Object.entries({octal:10,system:6,power:27,other:3,free:98,all:144})){
      await choose('pinFilter',k);
      assert.equal(await pins.locator('option').count(),n,k);
      assert.equal(await map.locator('.pin-pad:not(.off)').count(),n,k);
    }
    await choose('pinList',109);
    assert.ok((await contentOf('#pinDetail')).includes('PA14(JTCK/SWCLK)'));
    await layout('board');
    await page.locator('#pinReset').click();
    assert.equal(await pins.inputValue(),'1');
    assert.ok((await contentOf('#pinDetail')).includes('OCTOSPIM_P1_IO2'));
    await page.locator('#packageMap summary').click();
    const sources=await contentOf('#packageMap details');
    for(const doc of Object.values(data.pins.projects)){
      assert.ok(sources.includes(doc.report_sha256)&&sources.includes(doc.pinout_sha256));
    }
    console.log(width,'LQFP144 pin geometry, selectors and digests OK');
    await page.locator('#board details').last().locator('summary').click();
    await layout('board');
    await noError();
    console.log(width,'OK',data.runtime.length,'HAL sessions and segments');
    await context.close();
  }
} finally {
  await browser.close();
}
