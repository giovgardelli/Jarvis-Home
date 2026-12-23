"""LEDs stay dark 10pm-7am and never crash the voice loop."""
import time
import unittest

from helpers import install_stubs


class QuietHours(unittest.TestCase):
    def test_lights_by_hour(self):
        install_stubs()
        import led_controller as led
        writes = []
        led._available = True
        led._stick = type("Stick", (), {"set_color": lambda self, index, red, green, blue: writes.append((red, green, blue))})()
        real_dt = led.datetime
        try:
            for hour, should_light in [(21, True), (22, False), (3, False), (6, False), (7, True), (12, True)]:
                class FakeDT(real_dt):
                    @classmethod
                    def now(cls, tz=None):
                        return real_dt(2026, 10, 5, hour, 30, tzinfo=tz)
                led.datetime = FakeDT
                writes.clear()
                led.listening(); time.sleep(0.12)
                led.unauthorized(); led.uncertain(); led.error(); led.public_query()  # used to raise NameError
                time.sleep(0.05)
                lit = any(w != (0, 0, 0) for w in writes)
                self.assertEqual(lit, should_light, f"{hour}:30")
                led.off()
        finally:
            led.datetime = real_dt
            led.off()


class Lights(unittest.TestCase):
    def setUp(self):
        install_stubs()
        import led_controller as led
        self.led, self.writes = led, []
        self.saved = (led._available, led._stick, led.is_quiet_hours)
        led._available, led.is_quiet_hours = True, lambda: False
        led._stick = type("Stick", (), {"set_color": lambda _, index, red, green, blue:
                                        self.writes.append((red, green, blue))})()

    def tearDown(self):
        self.led.off()
        self.led._available, self.led._stick, self.led.is_quiet_hours = self.saved

    def test_a_solid_color_replaces_the_running_animation(self):
        """It used to be painted over by the wave within a few milliseconds."""
        for show, color in ((self.led.error, (200, 0, 0)), (self.led.public_query, (150, 150, 150))):
            self.led.wake_word()
            time.sleep(0.05)
            show()
            time.sleep(0.05)
            self.writes.clear()
            time.sleep(0.2)
            self.assertEqual(self.writes, [], "the wave has stopped")
            show()
            time.sleep(0.05)
            self.assertEqual(set(self.writes), {color})

    def test_breathing_sends_only_frames_that_differ(self):
        self.led.listening()
        time.sleep(0.6)
        self.led._stop_animation()
        frames = self.writes[::self.led.NUM_LEDS]
        self.assertTrue(frames)
        self.assertTrue(all(a != b for a, b in zip(frames, frames[1:])), frames)


if __name__ == "__main__":
    unittest.main()
