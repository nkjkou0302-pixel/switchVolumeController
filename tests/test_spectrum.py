import sys
from pathlib import Path
from unittest import TestCase, main

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spectrum import SpectrumAnalyzer, LoopbackSpectrum


class SpectrumTests(TestCase):
    def test_silence_is_flat(self):
        analyzer = SpectrumAnalyzer(48000, 2)
        levels = analyzer.push(np.zeros((4096, 2), dtype=np.float32))
        np.testing.assert_array_equal(levels, 0)

    def test_frequency_peak_follows_the_input(self):
        analyzer = SpectrumAnalyzer(48000, 2)
        for frequency in (250, 1000, 6000):
            signal = 0.15 * np.sin(2 * np.pi * frequency * np.arange(4096) / 48000)
            levels = analyzer.push(np.column_stack((signal, -signal)).astype(np.float32))
            peak = int(np.argmax(levels))
            self.assertLessEqual(analyzer.edges[peak], frequency)
            self.assertGreater(analyzer.edges[peak + 1], frequency)
            self.assertGreater(levels[peak], 0.6)
            self.assertTrue(np.all((levels >= 0) & (levels <= 1)))

    def test_quieter_input_makes_shorter_bars(self):
        analyzer = SpectrumAnalyzer(48000, 1)
        signal = np.sin(2 * np.pi * 1000 * np.arange(4096) / 48000).reshape(-1, 1)
        loud = analyzer.push(signal * 0.1).max()
        quiet = analyzer.push(signal * 0.01).max()
        self.assertGreater(loud, quiet)

    def test_stale_audio_goes_flat(self):
        visualizer = LoopbackSpectrum()
        visualizer.levels[:] = 1
        np.testing.assert_array_equal(visualizer.snapshot(), 0)


if __name__ == "__main__":
    main()
