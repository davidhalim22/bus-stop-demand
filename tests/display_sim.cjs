// Execute the Arduino Uno HEX file with a virtual serial port, pin 13 and I2C LCD.
// Usage: node tests/display_sim.cjs path/to/display.ino.hex (requires avr8js).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const avr = require('avr8js');

const flash = new Uint8Array(32768);
for (const line of fs.readFileSync(process.argv[2], 'utf8').trim().split(/\r?\n/)) {
  const record = Buffer.from(line.slice(1), 'hex');
  assert.equal(record.reduce((a, b) => a + b, 0) & 255, 0);
  if (record[3] === 0) flash.set(record.subarray(4, -1), record.readUInt16BE(1));
}
const cpu = new avr.CPU(new Uint16Array(flash.buffer));
const clock = 16000000;
new avr.AVRTimer(cpu, avr.timer0Config);
const port = new avr.AVRIOPort(cpu, avr.portBConfig);
const serial = new avr.AVRUSART(cpu, avr.usart0Config, clock);
const bus = new avr.AVRTWI(cpu, avr.twiConfig, clock);

let output = '', data = '', high = null;
const edges = [];
serial.onByteTransmit = b => { output += String.fromCharCode(b); };
port.addListener((value, old) => {
  if ((value ^ old) & 32) edges.push(cpu.cycles / (clock / 1000));
});
bus.eventHandler = {
  start() { bus.completeStart(); },
  stop() { bus.completeStop(); },
  connectToSlave(address) { bus.completeConnect(address === 0x27); },
  writeByte(value) {
    // One pulse per nibble. Keep character data, skip cursor/control commands.
    if ((value & 5) === 5) {
      if (high === null) high = value & 0xf0;
      else {
        data += String.fromCharCode(high | (value >> 4));
        high = null;
      }
    }
    bus.completeWrite(true);
  },
};

function advance(ms) {
  const limit = cpu.cycles + ms * clock / 1000;
  while (cpu.cycles < limit) {
    avr.avrInstruction(cpu);
    cpu.tick();
  }
}
function send(line, expected, row0, row1) {
  output = data = '';
  for (const ch of line + '\n') {
    serial.writeByte(ch.charCodeAt(0));
    advance(1.2);
  }
  advance(120);
  assert.equal(output.replace(/\r/g, '').trim(), expected, line);
  assert.equal(data, row0 ? row0.padEnd(16) + row1.padEnd(16) : '', line);
}
function blink(halfPeriod) {
  edges.length = 0;
  advance(halfPeriod * 2.2);
  assert.ok(edges.length >= 2);
  assert.ok(Math.abs(edges[1] - edges[0] - halfPeriod) < 3);
}
function steady() {
  edges.length = 0;
  advance(510);
  assert.equal(edges.length, 0);
  assert.equal(port.pinState(5), avr.PinState.High);
}

advance(1500);
send('DISP,12,4,8', 'ACK', 'Now:12 Soon:+4', 'Wait: 8 min');
steady();
send('DISP,abc,4,8', 'ERR');
blink(100);
send('LCD_OFF', 'ACK\nSTATUS LCD_OFF');
blink(500);
send('DISP,13,5,7', 'ACK');
send('DISP,14,,5,7', 'ERR');
blink(100);
send('LCD_ON', 'ACK\nSTATUS LCD_ON', 'Now:13 Soon:+5', 'Wait: 7 min');
steady();
send('DISP,13,5,7', 'ACK', 'Now:13 Soon:+5', 'Wait: 7 min');
for (const line of ['DISP,12,4,8,', 'DISP,101,4,8', 'DISP,0,-1,1', 'X'.repeat(50)]) {
  send(line, 'ERR');
}
send('DISP,100,100,99', 'ACK', 'Now:100 Soon+100', 'Wait: 99 min');
send('DISP,0,NA,NA\r', 'ACK', 'Now:0 Soon:NA', 'Wait: NA');
send('WAIT,1,4,300', 'ACK', 'Now:1 Soon:+4', 'Wait: 05:00');
send('WAIT,2,4,239', 'ACK', 'Now:2 Soon:+4', 'Wait: 03:59');
send('WAIT,2,4,301', 'ERR');
send('WAIT,2,4,NA', 'ERR');
send('LCD_OFF', 'ACK\nSTATUS LCD_OFF');
send('WAIT,1,4,1', 'ACK');
send('LCD_ON', 'ACK\nSTATUS LCD_ON', 'Now:1 Soon:+4', 'Wait: 00:01');
send('WAIT,1,4,0', 'ACK', 'Now:1 Soon:+4', 'Wait complete');
send('DISP,1,4,3', 'ACK', 'Now:1 Soon:+4', 'Wait: 3 min');
console.log('Uno simulation passed RT-01 to RT-05, LCD data, overflow, NA and bounds.');
