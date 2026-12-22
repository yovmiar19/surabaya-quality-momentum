"""Unit tests for signal / vol / exposure sizing (no network)."""
import math
import unittest

import bot


class SignalTests(unittest.TestCase):
    def test_uptrend_scores_positive(self):
        closes = [100.0 * (1.001 ** i) for i in range(200)]
        self.assertGreater(bot.momentum_signal(closes), 0)

    def test_downtrend_scores_negative(self):
        closes = [100.0 * (0.999 ** i) for i in range(200)]
        self.assertLess(bot.momentum_signal(closes), 0)

    def test_short_history_is_neutral(self):
        self.assertEqual(bot.momentum_signal([100.0] * 10), 0.0)


class VolTests(unittest.TestCase):
    def test_flat_series_zero_vol(self):
        self.assertEqual(bot.daily_vol([100.0] * 100), 0.0)

    def test_noisy_series_positive_vol(self):
        closes = [100.0 + (1 if i % 2 else -1) for i in range(200)]
        self.assertGreater(bot.daily_vol(closes), 0.01)


class ExposureTests(unittest.TestCase):
    def test_vol_target_clamped_high(self):
        # Very calm basket -> exposure capped, never lottery leverage.
        self.assertEqual(bot.gross_exposure(0.001, 100_000, 100_000, 100_000),
                         bot.MAX_EXPOSURE)

    def test_vol_target_clamped_low(self):
        self.assertEqual(bot.gross_exposure(0.05, 100_000, 100_000, 100_000),
                         bot.MIN_EXPOSURE)

    def test_drawdown_halves_then_flattens(self):
        calm = bot.gross_exposure(0.005, 100_000, 100_000, 100_000)
        halved = bot.gross_exposure(0.005, 99_100, 100_000, 100_000)
        self.assertAlmostEqual(halved, calm * 0.5)
        self.assertEqual(bot.gross_exposure(0.005, 98_500, 100_000, 100_000), 0.0)

    def test_gain_lock_trims(self):
        base = bot.gross_exposure(0.005, 100_000, 100_000, 100_000)
        locked = bot.gross_exposure(0.005, 101_000, 101_000, 100_000)
        self.assertAlmostEqual(locked, base * 0.5)

    def test_mppm_concavity_sanity(self):
        # gamma=10, two splits: +1% beats cash, -1% loses more than +1% gains.
        def mppm(r):
            g = (1.0 + (1.0 + r) ** -9) / 2.0
            return 252.0 / -9.0 * math.log(g)
        self.assertGreater(mppm(0.01), 0)
        self.assertLess(mppm(-0.01), -mppm(0.01))


if __name__ == "__main__":
    unittest.main()
