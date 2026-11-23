// Unit tests of decoder.js that the cross-check (random frames vs the bridge's
// Parse()) doesn't cover: 64-bit values as decimal strings, stale periodic
// fields, short frames, unknown IDs.  node can_table/test_decoder.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { bytesToJson, createCanDecoder } from './decoder.js';

const table = JSON.parse(readFileSync(new URL('./aee2010.json', import.meta.url), 'utf8'));

// 64-bit values: a number up to 2^53, a decimal string above
assert.equal(bytesToJson([0, 0, 0, 0, 0, 0, 0, 0]), 0);
assert.equal(bytesToJson([0x2A, 0, 0, 0, 0, 0, 0, 0]), 42);
assert.equal(bytesToJson([0, 0, 0, 0, 0, 0, 0x20, 0]), 9007199254740992);
assert.equal(bytesToJson([1, 0, 0, 0, 0, 0, 0x20, 0]), '9007199254740993');
assert.equal(bytesToJson([0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]), '18446744073709551615');
assert.equal(bytesToJson([0, 0, 0, 0, 0, 0, 0, 0x10]), '1152921504606846976');

const d = createCanDecoder(table);
// unknown IDs and short frames are ignored
assert.equal(d.feedHex('7FF', '0102030405060708', 0), false);
assert.equal(d.feedHex('0F6', '01020304050607', 0), false);
assert.deepEqual(d.values(0), {});

// 0x0F6: key position 2 (starting) in bits 3-4, factory mode bit 5, the rest
d.feedHex('0F6', '323C002710686883', 1000);
let v = d.values(1000);
assert.equal(v.EngineStatus, 2);
assert.equal(v.KeyPosition, 2);
assert.equal(v.Ignition, 1);
assert.equal(v.FactoryMode, 1);
assert.equal(v.CoolantTemperature, 0x3C);
assert.equal(v.Odometer, 0x002710);
assert.equal(v.ExternalTemperature, 0x68);
assert.equal(v.IsReverseEngaged, 1);
assert.equal(v.CarSignalLights, 0b110);  // left and right turn indicators

// 0x120 block 1: AlertHistory1 is the whole frame, little endian
d.feedHex('120', '41000000000000FF', 1000);
assert.equal(d.values(1000).AlertHistory1, '18374686479671623745');

// periodic messages (staleMs) drop out after 5 s without a frame, the others stay
d.feedHex('0B6', '0BB8012C00100020', 1000);
v = d.values(6500);
assert.equal(v.KeyPosition, undefined);
assert.equal(v.AlertHistory1, undefined);
assert.equal(v.Rpm, 3000);
assert.equal(v.Speed, 300);
d.feedHex('0F6', '0000000000000000', 6600);
assert.equal(d.values(6600).KeyPosition, 0);
// without a time, nothing is dropped
assert.equal(d.values().AlertHistory1, '18374686479671623745');

// 0x350 fan speed 0 = no value: the field keeps its value
d.feedHex('350', '0000000000060000', 0);
assert.equal(d.values().AirConditionerStatus & 0xFF00, 5 << 8);
d.feedHex('350', '0000000000000000', 0);
assert.equal(d.values().AirConditionerStatus & 0xFF00, 5 << 8);

// 0x1A1: door bits only from the doors pop-up
d.feedHex('1A1', '80DE00C000000000', 0);
assert.equal(d.values().DoorStatus, 0b11000000);   // front left (bit 7) and front right (bit 6)
d.feedHex('1A1', '0100000000000000', 0);
assert.equal(d.values().DoorStatus, 0b11000000);

// 0x276: Year = 2000 + 7 bits, urea a 14-bit value over bytes 5-6, the clock format isn't shown
d.feedHex('276', '9A0B170D2A3492C0', 0);
v = d.values();
assert.equal(v.Year, 2026);
assert.equal(v.Month, 11);
assert.equal(v.UreaRemaining, 0x1234);  // 0x92: show bit 7, urea's top 6 bits
assert.equal(v.ShowUreaRemaining, 1);
assert.equal(v.TIME_FORMAT_24H, undefined);

// 0x2E1: comparisons
d.feedHex('2E1', '1F1C', 0);
v = d.values();
assert.deepEqual([v.DeadlockActive, v.AutoHeadlampActive, v.PassengerAirbag, v.AutoWipingActive, v.EspDeactivated],
    [1, 1, 1, 1, 1]);

// 0x3E7: MaintenanceSignTimeBlinking is always 0; the VIN frames give no carstate.json field
d.feedHex('3E7', 'FF00000000', 0);
assert.equal(d.values().MaintenanceSignTimeBlinking, 0);
const before = Object.keys(d.values()).length;
d.feedHex('336', '565233', 0);
assert.equal(Object.keys(d.values()).length, before);

console.log('decoder tests OK');
