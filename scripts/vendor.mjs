// Puts the parts of PDF.js that the page uses, with their licenses, where the server looks for them. Runs after npm ci.
import fs from 'node:fs';
import path from 'node:path';

const from = path.resolve('node_modules/pdfjs-dist'), to = path.resolve('app/vendor/pdfjs');
for (const part of ['LICENSE', 'cmaps', 'standard_fonts', 'legacy/build/pdf.mjs', 'legacy/build/pdf.worker.mjs']) fs.cpSync(path.join(from, part), path.join(to, part), { recursive: true });
