'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const { mobileViewClass } = require('../whatsapp-ui.js');

test('chat view enables the mobile conversation class', () => {
  assert.equal(mobileViewClass('chat'), 'mobile-chat-open');
});

test('list view has no mobile conversation class', () => {
  assert.equal(mobileViewClass('list'), '');
});
