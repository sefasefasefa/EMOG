const { test } = require('node:test');
const assert = require('node:assert/strict');

const pkg = require('../package.json');

test('package.json exposes the node:test runner as npm test', () => {
  assert.equal(pkg.scripts.test, 'node --test');
});
