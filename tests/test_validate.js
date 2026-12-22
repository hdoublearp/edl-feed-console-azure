// node tests/test_validate.js
const fs = require('fs');
const path = require('path');
const { createValidator } = require('../app/web/validate.js');
const policy = JSON.parse(fs.readFileSync(path.join(__dirname, '../app/policy.json'), 'utf8'));
const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, 'vectors.json'), 'utf8'));
const v = createValidator(policy);
let fail = 0;
for (const [input, want, feed, override] of vectors) {
  const r = v.validate(input, feed, override);
  const got = r.ok ? r.value : r.code;
  if (got !== want) { fail++; console.log(`FAIL ${JSON.stringify(input)}: want ${want}, got ${got}`); }
}
console.log(`js: ${vectors.length - fail}/${vectors.length} passed`);
process.exit(fail ? 1 : 0);
