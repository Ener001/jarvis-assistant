// Microphone -> 16 kHz int16 frames of 1280 samples (80 ms), the size Jarvis's audio router uses.
class Downsampler extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.acc = 0; this.accN = 0; this.pos = 0;
    this.out = new Int16Array(1280); this.outN = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      // box-filter decimation: average the input samples that fall into each output sample
      this.acc += ch[i]; this.accN++; this.pos += 1;
      if (this.pos >= this.ratio) {
        this.pos -= this.ratio;
        const v = Math.max(-1, Math.min(1, this.acc / this.accN));
        this.out[this.outN++] = v < 0 ? v * 32768 : v * 32767;
        this.acc = 0; this.accN = 0;
        if (this.outN === this.out.length) {
          this.port.postMessage(this.out.buffer, [this.out.buffer]);
          this.out = new Int16Array(1280); this.outN = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor("downsampler", Downsampler);
