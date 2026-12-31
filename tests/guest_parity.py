import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def i(rd, rs, imm, fn=0, op=0x13):
    return ((imm & 4095) << 20) | (rs << 15) | (fn << 12) | (rd << 7) | op


def store(rs, base, off, size):
    return ((off & 4064) << 20) | (rs << 20) | (base << 15) | (size << 12) | ((off & 31) << 7) | 0x23


def load(rd, base, off, size):
    return i(rd, base, off, size, 3)


def emit(rs):
    return store(rs, 5, 0, 0)


def image(*words):
    return b''.join(x.to_bytes(4 if x & 3 == 3 else 2, 'little') for x in words)


def run(exe, path, guests, data, chunk, limit):
    env = dict(os.environ, CHIMERA_CHUNK=str(chunk), CHIMERA_MAX_STEPS=str(limit))
    with tempfile.TemporaryFile() as feed:
        feed.write(data)
        feed.seek(0)
        p = subprocess.run([exe, str(path), str(guests)], stdin=feed, capture_output=True,
                           timeout=30, env=env, check=True)
    log = p.stderr
    status = re.search(rb'(?m)^chimera: ns\[0\] (.+)$', log)
    steps = re.search(rb'chimera: n=(\d+) wall=\S+ steps=(\d+)', log)
    if b'failed' in log or not status or not steps or int(steps[1]) != guests:
        raise RuntimeError((exe, path.name, log[-512:]))
    return p.stdout, status[1], int(steps[2])


def check(name, code, output, ending=b'retval=0', *, guests=3, chunk=3, limit=192,
          data=b'', idle=b''):
    p = root / (name + '.bin')
    p.write_bytes(code)
    out, status, steps = run(cpu, p, 1, data, chunk, limit)
    if out != output or not status.endswith(ending):
        raise AssertionError((name, 'CPU', out, status, steps))
    rest, idle_steps = out, steps
    if data:
        rest, idle_status, idle_steps = run(cpu, p, 1, b'', chunk, limit)
        if rest != idle or not idle_status.endswith(b'retval=0') or steps == idle_steps:
            raise AssertionError((name, 'idle', rest, idle_status, idle_steps))
    want = (out + rest * (guests - 1), status, steps + idle_steps * (guests - 1))
    got = run(gpu, p, guests, data, chunk, limit)
    if got != want:
        raise AssertionError((name, got, want))
    print('PASS', name, guests, 'guests', got[2], 'steps', flush=True)


if len(sys.argv) != 3:
    sys.exit(f"usage: {sys.argv[0]} ./chimera-cpu ./chimera")
cpu, gpu = sys.argv[1:]
uart, ram, end, ecall = 0x100002b7, 0x80002337, 0x82000337, 0x73
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    regs = [0x53fd, uart, emit(7), 0x0385, i(0, 0, 45), emit(0), emit(7), ecall]
    check('compressed', image(*regs), b'\xff\0\0', chunk=1)
    check('addi16sp', image(uart, 0x6109, emit(2), 0x6121, emit(2), ecall),
          b'\x80\xc0', guests=5, chunk=1)
    check('addi16sp-zero', image(0x6101), b'',
          b'cause=2 addr=0x00006101 fault_pc=0x80000000')
    check('compressed-break', image(0x9002), b'',
          b'cause=3 addr=0x80000000 fault_pc=0x80000000')
    mem = [uart, ram, 0x89abd3b7, i(7, 7, -0x212)]
    for size, unsigned, off in [(0, 4, 4), (1, 5, 7), (2, 2, -1)]:
        mem += [store(7, 6, off, size)]
        for fn in (size, unsigned):
            mem += [load(8, 6, off, fn)]
            for shift in (0, 8, 16, 24):
                mem += [i(9, 8, shift, 5), emit(9)]
    check('widths', image(*mem, ecall), bytes.fromhex(
        'eeffffff ee000000 eecdffff eecd0000 eecdab89 eecdab89'), chunk=7)
    check('uart-split', image(uart, ram, load(7, 5, 0, 4), store(7, 6, 3, 2),
                              load(8, 6, 3, 2), emit(8), 0x00041463, emit(8), ecall),
          b'Q', guests=33, chunk=2, data=b'Q', idle=b'\0\0')
    patch = image(0x80000337, i(7, 0, 0x513), store(7, 6, 12, 1))
    check('rewrite', patch + bytes.fromhex('0000a00273000000'), b'', b'retval=42', chunk=3)
    check('timer', image(uart, 0x02004337, i(7, 0, 7), store(7, 6, 0, 2),
                         store(0, 6, 4, 2), i(8, 0, 0x344, 2, 0x73),
                         i(9, 0, 0x344, 2, 0x73), emit(8), emit(9), ecall),
          b'\0\x80', chunk=2)
    check('budget', image(0x6f), b'', b'step budget exhausted pc=0x80000000 steps=12 out=0', limit=12)
    check('cross-load', image(end, load(7, 6, -2, 2)), b'',
          b'cause=5 addr=0x81fffffe fault_pc=0x80000004')
    check('cross-store', image(end, store(0, 6, -1, 1)), b'',
          b'cause=7 addr=0x81ffffff fault_pc=0x80000004')
    for half, addr in [(1, b'82000000'), (3, b'81fffffe')]:
        check('final-half-' + str(half), image(end, i(7, 0, half), store(7, 6, -2, 1),
                                              i(0, 6, -2, 0, 0x67)), b'',
              b'cause=1 addr=0x' + addr + b' fault_pc=0x' + addr, chunk=2)
    check('rewrite-halfword', image(0x018000ef, 0x80000337, i(7, 0, 0x2a0),
                                    store(7, 6, 26, 1), 0x008000ef, ecall,
                                    i(10, 0, 1), 0x8067), b'', b'retval=42', chunk=64)
    check('cross-line-rewrite', image(0x020000ef, 0x80000337, 0x051303b7,
                                      store(7, 6, 30, 2), 0x010000ef, ecall,
                                      0x13, 0x13, i(11, 0, 42), 0x8067),
          b'', b'retval=42', chunk=64)
