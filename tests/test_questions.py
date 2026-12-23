"""Questions are answered, never carried out; polite requests are requests."""
import unittest

from jarvis_core.questions import is_question


class Questions(unittest.TestCase):
    def test_questions(self):
        for text in ("Is upstairs at 70?", "did you stop the music", "Hey Jarvis, did you cancel the timer",
                     "why did the music stop", "how do I turn down the volume", "when did the heat turn on",
                     "tell me if upstairs is at 70", "what’s the thermostat set to", "will the music stop by itself"):
            self.assertTrue(is_question(text), text)

    def test_requests(self):
        for text in ("stop the music", "can you stop the music?", "could you set upstairs to 70?",
                     "will you stop the music", "why don’t you turn it down", "is it possible to turn it down",
                     "see if you can make it warmer", "check the thermostat", "how about 70 degrees"):
            self.assertFalse(is_question(text), text)

    def test_only_the_start_of_the_sentence_counts(self):
        for text in ("set a timer for 10 minutes to check if the chicken is done",
                     "turn it up so I know what he's saying", "set the heat to 70 and tell me what it is now",
                     "remind me in an hour to check whether the dryer is finished"):
            self.assertFalse(is_question(text), text)
        for text in ("can you check if the heat is on", "I want to know if the timer is still running",
                     "I was wondering whether the music stopped", "do you know if you stopped the music"):
            self.assertTrue(is_question(text), text)

    def test_asking_politely_with_if(self):
        for text in ("I wonder if you could stop the music", "can you check if you can turn the volume down",
                     "I was wondering if you would turn the radio down", "I'd like you to stop the music"):
            self.assertFalse(is_question(text), text)


if __name__ == "__main__":
    unittest.main()
