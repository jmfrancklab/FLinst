from .gpib_eth import gpib_eth
import re
import time


class gigatronics(gpib_eth):
    def __init__(self, prologix_instance=None, address=13):
        super().__init__(prologix_instance, address)
        try:
            idstring = self.respond("*IDN?", lines=2)  # Check ID command
        except TimeoutError:
            raise TimeoutError(
                "I am not getting a response from the"
                " Gigatronics!!\nFirst, check to make sure it's on!!!"
            )
        print(idstring[0])
        print(idstring[1])
        if idstring[0][0:4] == "GIGA":
            print("idstring is", idstring)
            self.write("TR3")  # Set Free Run Trigger Mode
            self.write("LG")  # Set Log units in dBm
            # self.write(self.gpibaddress,'DD')         # Display Disable
        else:
            raise ValueError(
                "Not a Gigatronics power meter, returned ID string %s"
                % idstring
            )

    def read_power(self):
        """Read standard-mode power in dBm or return -999.9 on bad replies."""
        # Manual 30280, section 3.1.7 shows one digit before the decimal.
        # Firmware 4.12 also returns -31.011E+00. Require all five digits.
        return self.demand(
            r"[+-](?:[0-9]\.[0-9]{4}|[0-9]{2}\.[0-9]{3})E[+-][0-9]{2}"
        )

    def demand(self, value, tries=5):
        """Demand a numeric reply matching the regular expression `value`."""
        # {{{ Retry the read on incomplete replies or the meter's invalid
        #     reading marker. A retry does not send another trigger.
        for attempt in range(tries):
            try:
                response = self.readline()
            except (IndexError, TimeoutError):
                if attempt:
                    raise
                continue
            if re.fullmatch(value, response):
                power = float(response)
                if power != -999.9:
                    return power
            time.sleep(1e-4)
        print("failed to read a power!")
        return -999.9
        # }}}

    def close(self):
        super().close()
