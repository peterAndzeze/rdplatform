import unittest
from contextlib import nullcontext
from unittest.mock import patch

from rdplatform import model_transport


class ModelChatObserverTests(unittest.TestCase):
    def test_callbacks_surround_only_chat_on_the_current_context(self):
        model, payload, response = {"id": "local"}, {"max_tokens": 30}, {"id": "reply"}
        events = []

        def observe(sent_model, packet, reply):
            self.assertIs(sent_model, model)
            self.assertIs(packet, payload)
            events.append(reply)

        with patch.object(model_transport, "_request", return_value=response) as transport:
            with model_transport.observe_chat(observe):
                self.assertIs(model_transport.chat(model, payload), response)
            model_transport.chat(model, payload)
        self.assertEqual(events, [None, response])
        self.assertEqual(transport.call_count, 2)

    def test_observer_may_stop_a_call_before_transport_and_scope_is_restored(self):
        def reject(*_arguments):
            raise ValueError("different budget")

        with patch.object(model_transport, "_request", return_value={}) as transport:
            with self.assertRaisesRegex(ValueError, "different budget"):
                with model_transport.observe_chat(reject):
                    model_transport.chat({}, {})
            transport.assert_not_called()
            model_transport.chat({}, {})
        transport.assert_called_once()

    def test_experiment_scope_requires_authorization_before_transport(self):
        with patch.object(model_transport, "_request", return_value={}) as transport:
            with model_transport.observe_chat(lambda *_: None, require_authorization=True):
                with self.assertRaises(ValueError):
                    model_transport.chat({}, {})
                transport.assert_not_called()
                model_transport.chat({}, {}, authorize=nullcontext)
        transport.assert_called_once()
