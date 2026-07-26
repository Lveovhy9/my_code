import argparse
import math
import re
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np


# Default fixed AM channels. Edit these to your own monitored frequencies.
DEFAULT_CHANNEL_FREQS = [
    120_200_000,
    120_350_000,
    120_400_000,
]

A0 = 0.27105140069342
A1 = 0.43329793923448
A2 = 0.21812299954311
A3 = 0.06592544638803
A4 = 0.01081174209837
A5 = 0.00077658482522
A6 = 0.00001388721735


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Multi-channel rtl-airband-style AM demodulator. "
            "One wideband IQ file in, one WAV per fixed channel out."
        )
    )
    parser.add_argument("--input", required=True, help="Path to IQ file")
    parser.add_argument(
        "--input-format",
        default="cs16",
        choices=["cu8", "cs8", "cs16", "cf32"],
        help="IQ format: cu8 for rtl_sdr raw, cs16 for int16 IQ, cf32 for float IQ",
    )
    parser.add_argument("--skip-bytes", type=int, default=100, help="Bytes to skip before IQ samples")
    parser.add_argument("--sample-rate", required=True, type=float, help="Wideband IQ sample rate in Hz")
    parser.add_argument("--center-freq", required=True, type=float, help="Wideband center frequency in Hz")
    parser.add_argument(
        "--channels",
        default=",".join(str(freq) for freq in DEFAULT_CHANNEL_FREQS),
        help="Comma-separated AM channel frequencies in Hz",
    )
    parser.add_argument("--audio-rate", type=float, default=16000.0, help="Target audio rate in Hz")
    parser.add_argument(
        "--method",
        default="sdr-narrowband",
        choices=["sdr-narrowband", "fft-bin"],
        help="AM demod method",
    )
    parser.add_argument("--fft-size", type=int, default=1024, help="FFT size used for channel bin sampling")
    parser.add_argument("--bandwidth", type=float, default=10000.0, help="Narrowband AM audio/RF bandwidth in Hz")
    parser.add_argument("--decim", type=int, default=32, help="Early decimation factor for sdr-narrowband")
    parser.add_argument(
        "--decim-method",
        default="moving-average",
        choices=["moving-average", "block"],
        help="Early decimation method for sdr-narrowband",
    )
    parser.add_argument(
        "--demod-workers",
        type=int,
        default=1,
        help="Parallel workers for sdr-narrowband channels; 1 keeps serial demodulation",
    )
    parser.add_argument("--ampfactor", type=float, default=1.0, help="Extra output gain")
    parser.add_argument("--max-seconds", type=float, default=0.0, help="Only read this many seconds; 0 means full file")
    parser.add_argument("--output-dir", default="multi_am_output", help="Directory for output WAV files")
    parser.add_argument("--prefix", default="am", help="Output WAV filename prefix")
    return parser.parse_args()


def parse_channel_freqs(text: str) -> List[float]:
    freqs = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        freqs.append(float(part))
    if not freqs:
        raise ValueError("At least one channel frequency is required.")
    return freqs


def safe_freq_label(freq_hz: float) -> str:
    mhz = freq_hz / 1e6
    label = f"{mhz:.6f}".rstrip("0").rstrip(".")
    return re.sub(r"[^0-9A-Za-z]+", "_", label)


def read_iq(path: str, fmt: str, skip_bytes: int, sample_rate: float, max_seconds: float) -> np.ndarray:
    dtype = {
        "cu8": np.uint8,
        "cs8": np.int8,
        "cs16": np.int16,
        "cf32": np.float32,
    }[fmt]

    count = -1
    if max_seconds > 0:
        count = int(round(sample_rate * max_seconds)) * 2

    with open(path, "rb") as file:
        if skip_bytes:
            file.seek(skip_bytes)
        raw = np.fromfile(file, dtype=dtype, count=count)

    if raw.size < 2:
        raise ValueError("IQ file does not contain enough I/Q samples.")

    if raw.size % 2:
        raw = raw[:-1]

    raw = raw.reshape(-1, 2)
    if fmt == "cu8":
        i = (raw[:, 0].astype(np.float32) - 127.5) / 127.5
        q = (raw[:, 1].astype(np.float32) - 127.5) / 127.5
    elif fmt == "cs8":
        i = raw[:, 0].astype(np.float32) / 128.0
        q = raw[:, 1].astype(np.float32) / 128.0
    elif fmt == "cs16":
        i = raw[:, 0].astype(np.float32) / 32768.0
        q = raw[:, 1].astype(np.float32) / 32768.0
    else:
        i = raw[:, 0].astype(np.float32)
        q = raw[:, 1].astype(np.float32)

    iq = i + 1j * q
    return (iq - np.mean(iq)).astype(np.complex64)


def rtl_airband_window(fft_size: int) -> np.ndarray:
    n = np.arange(fft_size, dtype=np.float64)
    phase = 2.0 * math.pi * n / (fft_size - 1)
    win = (
        A0
        - A1 * np.cos(phase)
        + A2 * np.cos(2.0 * phase)
        - A3 * np.cos(3.0 * phase)
        + A4 * np.cos(4.0 * phase)
        - A5 * np.cos(5.0 * phase)
        + A6 * np.cos(6.0 * phase)
    )
    return win.astype(np.float32)


def bin_index_for_offset(offset_hz: float, sample_rate: float, fft_size: int) -> int:
    return int(np.round(offset_hz / sample_rate * fft_size)) % fft_size


def dc_block(samples: np.ndarray, rate: float = 0.0025) -> np.ndarray:
    out = np.empty_like(samples, dtype=np.float32)
    offset = 0.0
    for idx, value in enumerate(samples.astype(np.float32, copy=False)):
        cleaned = float(value) - offset
        offset += cleaned * rate
        out[idx] = cleaned
    return out


def agc_audio(wavein: np.ndarray, effective_audio_rate: float, ampfactor: float) -> np.ndarray:
    if wavein.size == 0:
        return np.zeros(0, dtype=np.float32)

    agcavgfast = float(np.mean(wavein[: min(100, wavein.size)]) + 1e-6)
    waveout = np.empty_like(wavein, dtype=np.float32)

    for idx, mag in enumerate(wavein.astype(np.float32, copy=False)):
        agcavgfast = agcavgfast * 0.995 + float(mag) * 0.005
        sample = (float(mag) - agcavgfast) / max(agcavgfast * 1.5, 1e-9)
        if abs(sample) > 0.8:
            sample *= 0.85
            agcavgfast *= 1.15
        waveout[idx] = sample * ampfactor

    waveout = dc_block(waveout, rate=100.0 / effective_audio_rate)
    peak = float(np.max(np.abs(waveout))) if waveout.size else 0.0
    if peak > 0.0:
        waveout /= peak * 1.05
    return waveout.astype(np.float32)


def design_lowpass(cutoff_hz: float, transition_hz: float, sample_rate: float, max_taps: int = 511) -> np.ndarray:
    transition_hz = max(transition_hz, sample_rate / 2000.0)
    taps = int(math.ceil(4.0 * sample_rate / transition_hz))
    taps = max(taps, 63)
    taps = min(taps, max_taps)
    if taps % 2 == 0:
        taps += 1

    n = np.arange(taps, dtype=np.float64) - (taps - 1) / 2.0
    fc = cutoff_hz / sample_rate
    impulse = 2.0 * fc * np.sinc(2.0 * fc * n)
    window = np.hamming(taps)
    taps_out = impulse * window
    taps_out /= np.sum(taps_out)
    return taps_out.astype(np.float32)


def apply_fir_real(samples: np.ndarray, taps: np.ndarray) -> np.ndarray:
    return np.convolve(samples.astype(np.float32, copy=False), taps, mode="same").astype(np.float32)


def apply_fir_complex(samples: np.ndarray, taps: np.ndarray) -> np.ndarray:
    real = np.convolve(samples.real.astype(np.float32, copy=False), taps, mode="same")
    imag = np.convolve(samples.imag.astype(np.float32, copy=False), taps, mode="same")
    return real.astype(np.float32) + 1j * imag.astype(np.float32)


def find_lut_period(offset_hz: float, sample_rate: float, max_period: int = 20000, tolerance: float = 1e-12) -> Tuple[int | None, float]:
    if offset_hz == 0:
        return 1, 0.0

    best_period = None
    best_error = float("inf")
    ratio = abs(offset_hz) / sample_rate
    for period in range(1, max_period + 1):
        cycles = round(ratio * period)
        error = abs(ratio * period - cycles)
        if error < best_error:
            best_period = period
            best_error = error
            if error <= tolerance:
                break
    return best_period if best_error <= tolerance else None, best_error


def mix_to_baseband(iq: np.ndarray, sample_rate: float, offset_hz: float) -> np.ndarray:
    if offset_hz == 0:
        return iq.astype(np.complex64, copy=False)

    period, _ = find_lut_period(offset_hz, sample_rate)
    if period is not None:
        n = np.arange(period, dtype=np.float32)
        table = np.exp(-1j * 2.0 * np.pi * offset_hz * n / sample_rate).astype(np.complex64)
        reps = (iq.size + period - 1) // period
        osc = np.tile(table, reps)[: iq.size]
        return (iq * osc).astype(np.complex64)

    n = np.arange(iq.size, dtype=np.float64)
    osc = np.exp(-1j * 2.0 * np.pi * offset_hz * n / sample_rate)
    return (iq * osc).astype(np.complex64)


def decimate_block_average(samples: np.ndarray, decim: int) -> Tuple[np.ndarray, float]:
    usable = (samples.size // decim) * decim
    if usable <= 0:
        raise ValueError("not enough samples for decimation")
    trimmed = samples[:usable]
    blocks = trimmed.reshape(-1, decim)
    return blocks.mean(axis=1).astype(np.complex64), float(decim)


def decimate_moving_average(samples: np.ndarray, decim: int) -> Tuple[np.ndarray, float]:
    taps = np.ones(decim, dtype=np.float32) / float(decim)
    real = np.convolve(samples.real.astype(np.float32, copy=False), taps, mode="valid")[::decim]
    imag = np.convolve(samples.imag.astype(np.float32, copy=False), taps, mode="valid")[::decim]
    return real.astype(np.float32) + 1j * imag.astype(np.float32), float(decim)


def resample_linear(samples: np.ndarray, input_rate: float, output_rate: float) -> np.ndarray:
    if samples.size == 0 or input_rate == output_rate:
        return samples.copy()

    duration = samples.size / input_rate
    out_count = max(1, int(round(duration * output_rate)))
    old_x = np.linspace(0.0, duration, samples.size, endpoint=False, dtype=np.float64)
    new_x = np.linspace(0.0, duration, out_count, endpoint=False, dtype=np.float64)
    real = np.interp(new_x, old_x, samples.real)
    imag = np.interp(new_x, old_x, samples.imag)
    return real.astype(np.float32) + 1j * imag.astype(np.float32)


def normalize_audio(audio: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak <= 0.0:
        return audio.astype(np.float32, copy=False)
    return (audio / (peak * 1.05)).astype(np.float32)


def demodulate_one_sdr_narrowband(
    iq: np.ndarray,
    sample_rate: float,
    center_freq: float,
    channel_freq: float,
    audio_rate: float,
    bandwidth: float,
    decim: int,
    decim_method: str,
    ampfactor: float,
) -> np.ndarray:
    offset_hz = channel_freq - center_freq
    mixed = mix_to_baseband(iq, sample_rate, offset_hz)

    if decim_method == "block":
        channel, decim_used = decimate_block_average(mixed, decim)
    elif decim_method == "moving-average":
        channel, decim_used = decimate_moving_average(mixed, decim)
    else:
        raise ValueError(f"unknown decim method: {decim_method}")

    low_rate = sample_rate / decim_used
    cutoff = min(bandwidth / 2.0, low_rate * 0.45)
    rf_taps = design_lowpass(cutoff, max(bandwidth * 0.1, 500.0), low_rate, max_taps=511)
    channel = apply_fir_complex(channel, rf_taps)

    channel = resample_linear(channel, low_rate, audio_rate)
    audio = np.abs(channel).astype(np.float32)
    audio = dc_block(audio, rate=100.0 / audio_rate)
    af_taps = design_lowpass(bandwidth / 2.0, max((bandwidth / 2.0) * 0.1, 300.0), audio_rate, max_taps=511)
    audio = apply_fir_real(audio, af_taps)
    return normalize_audio(audio * ampfactor)


def demodulate_multi_fft_bin(
    iq: np.ndarray,
    sample_rate: float,
    center_freq: float,
    channel_freqs: List[float],
    audio_rate: float,
    fft_size: int,
    ampfactor: float,
) -> Tuple[Dict[float, np.ndarray], float]:
    if iq.size < fft_size:
        raise ValueError("IQ sample count is smaller than fft-size.")

    hop = max(1, int(round(sample_rate / audio_rate)))
    effective_audio_rate = sample_rate / hop
    window = rtl_airband_window(fft_size)
    offsets = [freq - center_freq for freq in channel_freqs]
    target_bins = [bin_index_for_offset(offset, sample_rate, fft_size) for offset in offsets]

    frame_starts = np.arange(0, iq.size - fft_size + 1, hop, dtype=np.int64)
    waveins = {
        freq: np.empty(frame_starts.size, dtype=np.float32)
        for freq in channel_freqs
    }

    for frame_idx, start in enumerate(frame_starts):
        spectrum = np.fft.fft(iq[start:start + fft_size] * window)
        for freq, target_bin in zip(channel_freqs, target_bins):
            waveins[freq][frame_idx] = np.abs(spectrum[target_bin]).astype(np.float32)

    audios = {
        freq: agc_audio(wavein, effective_audio_rate, ampfactor)
        for freq, wavein in waveins.items()
    }
    return audios, effective_audio_rate


def demodulate_multi_sdr_narrowband(
    iq: np.ndarray,
    sample_rate: float,
    center_freq: float,
    channel_freqs: List[float],
    audio_rate: float,
    bandwidth: float,
    decim: int,
    decim_method: str,
    ampfactor: float,
    demod_workers: int = 1,
) -> Tuple[Dict[float, np.ndarray], float]:
    if iq.size < decim:
        raise ValueError("IQ sample count is smaller than decimation factor.")

    def demod_one(freq: float) -> Tuple[float, np.ndarray]:
        return freq, demodulate_one_sdr_narrowband(
            iq=iq,
            sample_rate=sample_rate,
            center_freq=center_freq,
            channel_freq=freq,
            audio_rate=audio_rate,
            bandwidth=bandwidth,
            decim=decim,
            decim_method=decim_method,
            ampfactor=ampfactor,
        )

    worker_count = max(1, int(demod_workers or 1))
    if worker_count <= 1 or len(channel_freqs) <= 1:
        audios = {freq: demod_one(freq)[1] for freq in channel_freqs}
    else:
        worker_count = min(worker_count, len(channel_freqs))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            audios = dict(executor.map(demod_one, channel_freqs))
    return audios, audio_rate


def demodulate_multi(
    iq: np.ndarray,
    sample_rate: float,
    center_freq: float,
    channel_freqs: List[float],
    audio_rate: float,
    fft_size: int,
    ampfactor: float,
    method: str = "sdr-narrowband",
    bandwidth: float = 10000.0,
    decim: int = 32,
    decim_method: str = "moving-average",
    demod_workers: int = 1,
) -> Tuple[Dict[float, np.ndarray], float]:
    if method == "fft-bin":
        return demodulate_multi_fft_bin(
            iq=iq,
            sample_rate=sample_rate,
            center_freq=center_freq,
            channel_freqs=channel_freqs,
            audio_rate=audio_rate,
            fft_size=fft_size,
            ampfactor=ampfactor,
        )
    if method == "sdr-narrowband":
        return demodulate_multi_sdr_narrowband(
            iq=iq,
            sample_rate=sample_rate,
            center_freq=center_freq,
            channel_freqs=channel_freqs,
            audio_rate=audio_rate,
            bandwidth=bandwidth,
            decim=decim,
            decim_method=decim_method,
            ampfactor=ampfactor,
            demod_workers=demod_workers,
        )
    raise ValueError(f"unknown demod method: {method}")


def write_wav(path: Path, samples: np.ndarray, sample_rate: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(round(sample_rate)))
        wav.writeframes(pcm.tobytes())


def validate_channels(center_freq: float, sample_rate: float, channel_freqs: List[float]) -> None:
    half_bw = sample_rate / 2.0
    for freq in channel_freqs:
        offset = freq - center_freq
        if abs(offset) > half_bw:
            print(
                "WARNING: channel is outside IQ bandwidth: "
                f"channel={freq:.0f} Hz, offset={offset:.0f} Hz, half_bw={half_bw:.0f} Hz"
            )


def main():
    args = parse_args()
    channel_freqs = parse_channel_freqs(args.channels)
    validate_channels(args.center_freq, args.sample_rate, channel_freqs)

    iq = read_iq(
        path=args.input,
        fmt=args.input_format,
        skip_bytes=args.skip_bytes,
        sample_rate=args.sample_rate,
        max_seconds=args.max_seconds,
    )

    audios, effective_audio_rate = demodulate_multi(
        iq=iq,
        sample_rate=args.sample_rate,
        center_freq=args.center_freq,
        channel_freqs=channel_freqs,
        audio_rate=args.audio_rate,
        fft_size=args.fft_size,
        ampfactor=args.ampfactor,
        method=args.method,
        bandwidth=args.bandwidth,
        decim=args.decim,
        decim_method=args.decim_method,
        demod_workers=args.demod_workers,
    )

    output_dir = Path(args.output_dir)
    print(f"Input IQ samples: {iq.size}")
    print(f"Center frequency: {args.center_freq:.0f} Hz")
    print(f"IQ sample rate: {args.sample_rate:.0f} Hz")
    print(f"Output audio rate: {effective_audio_rate:.3f} Hz")
    print(f"Demod method: {args.method}")
    print(f"Channels: {', '.join(f'{freq:.0f}' for freq in channel_freqs)}")

    for freq, audio in audios.items():
        label = safe_freq_label(freq)
        output_path = output_dir / f"{args.prefix}_{label}MHz.wav"
        write_wav(output_path, audio, effective_audio_rate)
        offset = freq - args.center_freq
        print(f"Wrote {output_path}  channel={freq:.0f} Hz  offset={offset:.0f} Hz")


if __name__ == "__main__":
    main()
