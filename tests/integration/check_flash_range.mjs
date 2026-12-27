import { readFileSync } from 'node:fs';
import { validateFlash } from '../../apps/manager/jobs/firmware.mjs';

const verdicts = JSON.parse(readFileSync(0, 'utf8')).map(artifact => {
  try {
    validateFlash(artifact);
    return true;
  } catch (error) {
    if (error.code !== 'INCOMPATIBLE') throw error;
    return false;
  }
});
process.stdout.write(JSON.stringify(verdicts));
