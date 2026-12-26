import { basename, dirname } from 'node:path';
import { isDeepStrictEqual as equal } from 'node:util';
import { inDirectory, object, readJSON } from './report-files.mjs';

const sha = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s);
function proof(ok, field) {
  if (!ok) throw new Error(`Linux CubeMX 时钟复核不匹配（${field}）`);
}

// These are the independent ST reader and its pinned inputs from
// tests/firmware/test_clock.py. No suite, project, or application BIN is pinned.
const readerInputs = {
  'CMSIS/Device/ST/STM32H7xx/Source/Templates/system_stm32h7xx.c':
    '29459e922f8c9e99fbee1008c09d5242fcd5ac4ceff4125b0133a73fc5731302',
  'STM32H7xx_HAL_Driver/Src/stm32h7xx_hal_rcc.c':
    'd94087028f3cfde2ce9e5d5c38b4daa594823c452052d1455a56e07cd33bd7c8',
  'STM32H7xx_HAL_Driver/Src/stm32h7xx_hal_rcc_ex.c':
    'ba3ffa42989a60a93e8de7f148cde4fa22c6853223d00d5d9954ad370c6012fe',
};
const clockSources = {
  'clock_model.py': '5e64247b8de265566edb0db425e2135c3774500e7b621eb5ee8d68339c2c110c',
  'clock_probe.c': '644f821a9f89e2c670e74f6137461be82776cd2d71d52c953a50457057bd2707',
  'h723_clock.py': '25495bff6b96a0387f1dd0b2ec379ef2cff38ecca7cd949237c46e910f02b52e',
  'hal_clock_model.py': 'c536aa2693aa1d9e2b971feb423ae83ac75ed5e846199ec3389a14b884c3ea66',
};
const reader = {
  inputs: readerInputs, sha256: 'a56e558dd573c1e80031c623313afc770a17ea094c9e9637a448b7b706cd91f4',
  entry: 0x080004a9, samples: 0x20000008,
  sections: {
    '.text': { base: 0x08000000, bytes: 1304, noload: false, offset: 65536 },
    '.rodata': { base: 0x08000518, bytes: 16, noload: false, offset: 66840 },
    '.data': { base: 0x20000000, bytes: 8, noload: false, offset: 131072 },
    '.bss': { base: 0x20000008, bytes: 36, noload: true, offset: 131080 },
  },
};

// Only the laboratory H723ZE profile is supported. Check the source declarations,
// the full synthetic MMIO snapshot, and the independent ST readback separately.
const common = {
  hse_hz: 25000000, pll1: { m: 5, n: 104, p: 1 }, pll1_in_hz: 5000000, pll1_vco_hz: 520000000,
  pll2: { m: 5, n: 96, q: 4 }, pll2_in_hz: 5000000, pll2_vco_hz: 480000000,
  cpu_hz: 520000000, axi_hz: 260000000, ahb_hz: 260000000, uart_hz: 120000000,
  uart_source: 'PLL2_Q', boost: false, flash_latency: 3, flash_wrhighfreq: 3,
};
const declared = {
  ...common, source: 'HSE', bypass: false, vos: 'VOS0', ahb_div: 2, apb_div: 2,
  apb_hz: 130000000, provenance: 'synthetic-nominal',
};
const readback = {
  sysclk_hz: common.cpu_hz, cpu_hz: common.cpu_hz, ahb_hz: common.ahb_hz, axi_hz: common.axi_hz,
  apb1_hz: declared.apb_hz, apb2_hz: declared.apb_hz, apb3_hz: declared.apb_hz,
  apb4_hz: declared.apb_hz, uart_hz: common.uart_hz,
};
const nominal = {
  ...common, ...readback, brr: 40, actual_baud: 3000000, partition: '00', vos_bits: 0,
  systick_cycles: common.cpu_hz / 1000,
};
const registers = {
  FLASH_ACR: 0x33, FLASH_OPTSR2_CUR: 0, PWR_CR3: 2, PWR_CSR1: 0x2000, PWR_D3CR: 0x2000,
  RCC_APB1LENR: 0x40000, RCC_CFGR: 0x1b, RCC_CR: 0x0f030025, RCC_D1CFGR: 0x48,
  RCC_D2CCIP2R: 1, RCC_D2CFGR: 0x440, RCC_D3CFGR: 0x40, RCC_PLL1DIVR: 0x01010067,
  RCC_PLL1FRACR: 0, RCC_PLL2DIVR: 0x0103025f, RCC_PLL2FRACR: 0,
  RCC_PLLCFGR: 0x01ff0099, RCC_PLLCKSELR: 0x02005052,
  SYST_CSR: 7, SYST_RVR: nominal.systick_cycles - 1, USART3_BRR: nominal.brr,
  USART3_CR1: 13, USART3_CR2: 0, USART3_PRESC: 0,
};
const octospi = {
  divisor: 4, kernel: 'D1HCLK', mdma_request: 22, nominal_hz: common.ahb_hz / 4,
  registers: { MDMA_C0TBR: 22, OCTOSPI1_DCR2: 3, RCC_AHB3ENR: 0x204001, RCC_D1CCIPR: 0 },
};
const scope = {
  schema_version: 1, kind: 'siant-h723-hal-clocks', scope: 'synthetic_mmio', measured_hz: null,
  hardware_verified: false, deployable: false, flashed: false, external_access: false,
  assumed_hse_hz: common.hse_hz, flash_acr_reset: 0x37, cpu_model: 'Cortex-M7',
  double_probe: 'vcvt.f64.f32', repeat_matched: true,
};

function image(raw, name, project, bin_sha256, vendor, controller) {
  const expected = {
    name, project, bin_sha256, cpu_model: 10, endpoint: vendor ? 'main_loop' : 'board_receive',
    systick_irq_increment: 1, flash_acr_at_switch: scope.flash_acr_reset,
    inherited_test: { initial: 0x07, at_switch: vendor ? 0x07 : 0x37,
      after: vendor ? 0x03 : 0x33, timing_valid: !vendor },
  };
  proof(equal(raw, { ...expected, nominal, registers, st_readback: readback,
    octospi: controller ? octospi : null }), name);
  const { registers: _registers, ...bus } = octospi;
  return { ...expected, flash_acr_after: raw.registers.FLASH_ACR, octospi: controller ? bus : null };
}

// Read a bounded regular file selected by the local operator at startup.
// The suite supplies the image identities, never paths from the clock report.
export function readClocks(path, acceptance_sha256, wheel_sha256) {
  proof(typeof path === 'string' && path.endsWith('.json') &&
    /^[^\x00-\x1F/\\]+\.json$/u.test(basename(path)), 'file');
  const name = basename(path), hashes = new Map();
  const report = inDirectory(dirname(path), dir => readJSON(dir, name, 64 * 1024, hashes));
  const { reader: st, fixtures, images, ...header } = report;
  proof(equal(header, { ...scope, acceptance_sha256, wheel_sha256 }), 'scope');
  proof(equal(st, reader) && object(fixtures) && sha(fixtures['hal_model.py']) && sha(fixtures['boot_model.py']) &&
    equal(fixtures, { ...clockSources, 'hal_model.py': fixtures['hal_model.py'], 'boot_model.py': fixtures['boot_model.py'] }),
  'reader');
  proof(Array.isArray(images) && images.length === 10, 'images');
  return {
    declaration(clock) { proof(equal(clock, declared), 'declaration'); },
    model(hal, boot) {
      proof(hal === fixtures['hal_model.py'] && boot === fixtures['boot_model.py'], 'fixtures');
    },
    finish(projects, groups) {
      const checked = [];
      for (const [key, row] of Object.entries(projects)) {
        const group = key.split('/')[0];
        const id = group + '-rx' + row.rx_stream;
        checked.push(image(images.find(r => r?.name === id), id, key, row.sha256['SiANT_H723ZE.bin'],
          group === 'boards' || group === 'ospi', group === 'ospi'));
      }
      for (const row of groups.ospi) {
        const id = 'bind-rx' + row.settings.rx_stream;
        checked.push(image(images.find(r => r?.name === id), id, null, row.binding.bin_sha256, false, true));
      }
      proof(new Set(checked.map(row => row.bin_sha256)).size === 10, 'distinct_images');
      return {
        ...header, report_sha256: hashes.get(name), reader_sha256: st.sha256,
        nominal: images[0].nominal, st_readback: images[0].st_readback, images: checked,
      };
    },
  };
}
