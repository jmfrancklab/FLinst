import importlib.util
import pathlib
import unittest

import numpy as np

# {{{ Load the descriptor without importing hardware drivers.
spec = importlib.util.spec_from_file_location(
    "channel_property",
    pathlib.Path(__file__).resolve().parents[2]
    / "Instruments/channel_property.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
channel_property = module.channel_property
# }}}


class DemoInstrument:
    """Simple fixture class to demonstrate channel_property get/set
    behavior."""

    def __init__(self, channel_count):
        """Store channel values and known output states for proxy sizing."""
        self.values = list(range(channel_count))
        self._known_output_state = [0 for _ in self.values]

    @channel_property
    def voltage(self, channel):
        """Return the stored value for the requested channel."""
        return self.values[channel]

    @voltage.setter
    def voltage(self, channel, value):
        """Update the stored value for the requested channel."""
        self.values[channel] = value
        return


class TestChannelProperty(unittest.TestCase):
    """Verify channel_property indexing, assignment, and error behavior."""

    def test_scalar_get_set(self):
        """Exercise scalar indexing and assignment."""
        inst = DemoInstrument(3)
        self.assertEqual(inst.voltage[1], 1)
        inst.voltage[2] = 4.5
        self.assertEqual(inst.voltage[2], 4.5)

    def test_slice_get_set(self):
        """Exercise slice indexing and scalar broadcasting."""
        inst = DemoInstrument(4)
        self.assertEqual(inst.voltage[1:3], [1, 2])
        inst.voltage[0:2] = 7.0
        self.assertEqual(inst.voltage[0:3], [7.0, 7.0, 2])

    def test_list_get_set(self):
        """Exercise list indexing and list assignment."""
        inst = DemoInstrument(4)
        self.assertEqual(inst.voltage[[0, 2]], [0, 2])
        inst.voltage[[1, 3]] = [8.0, 9.0]
        self.assertEqual(inst.voltage[0:4], [0, 8.0, 2, 9.0])

    def test_numpy_vector_set(self):
        """Exercise numpy vector assignment for channel values."""
        inst = DemoInstrument(3)
        inst.voltage[0:3] = np.array([1.0, 2.0, 3.0])
        self.assertEqual(inst.voltage[0:3], [1.0, 2.0, 3.0])

    def test_direct_numpy_vector_set(self):
        """Exercise direct vector assignment across all channels."""
        inst = DemoInstrument(3)
        inst.voltage = np.array([3.0, 3.0, 3.0])
        self.assertEqual(inst.voltage, [3.0, 3.0, 3.0])

    def test_len_and_iter(self):
        """Exercise len() and iteration of the proxy."""
        inst = DemoInstrument(3)
        self.assertEqual(len(inst.voltage), 3)
        self.assertEqual(list(inst.voltage), [0, 1, 2])

    def test_invalid_index_and_direct_set(self):
        """Exercise error paths for invalid index and direct attribute set."""
        inst = DemoInstrument(2)
        with self.assertRaises(IndexError):
            _ = inst.voltage[5]
        with self.assertRaises(AttributeError):
            # Assignment to a scalar without indexing is not allowed.
            inst.voltage = 3


if __name__ == "__main__":
    # {{{ Allow running this module directly for demonstration.
    #     This keeps the module usable as a simple, executable example.
    unittest.main()
    # }}}
