import socket
import time
import numpy as np
import logging
from numpy import r_


class prologix_connection(object):
    """This controls the IP connection to the prologix -- all classes
    that use prologix must be nested inside a prologix_connection with
    block.

    Contains both the TCP connection to the prologix device and a record
    of which instrument we are "facing".
    """

    def __init__(self, ip="192.168.0.162", port=1234, timeout=None):
        # CODEX: explain to me in the conversation why this timeout was
        #        added.  We have used many many instruments before
        #        WITHOUT this setting, and furthermore, I remember that
        #        timeout does NOT play will with grabbing long
        #        datastreams
        """
        Parameters
        ==============
        ip : string
            the ip adress of the prologix adapter
        port : int
            the socket of the prologix ip adapter
        timeout : float or None
            Optional TCP connection and controller identification timeout,
            in seconds. None preserves the blocking connection behavior.
        """
        self.current_address = None
        self.current_eos = None
        self.opened_port = None
        self.opened_ip = None
        self.requested_ip = ip
        self.socket = None
        self.timeout = timeout
        try:
            self.open(ip, port)
        except Exception:
            if self.socket is not None:
                self.socket.close()
            raise
        return

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception_value, traceback):
        self.close()
        return

    def open(self, ip, port):
        self.socket = socket.socket(
            socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP
        )
        if self.timeout is not None:
            self.socket.settimeout(self.timeout)
        try:
            self.socket.connect((ip, port))
        except Exception:
            raise ValueError(
                "Can't connect to port " + str(port) + " on " + ip
            )
        self.socket.send(("++mode 1" + "\r").encode("utf-8"))
        self.socket.send(("++ifc" + "\r").encode("utf-8"))
        self.socket.send(("++auto 0" + "\r").encode("utf-8"))
        self.socket.send(("++eoi 0" + "\r").encode("utf-8"))
        # self.socket.send(("++eos\r").encode('ascii'))
        # eos = self.socket.recv(1000).decode('ascii')
        # print("current eos",eos)
        self.socket.send(("++ver\r").encode("utf-8"))
        versionstring = self.socket.recv(1000).decode("utf-8")
        if versionstring[0:8] == "Prologix":
            print("connected to", versionstring)
        else:
            raise RuntimeError(
                "Error! can't find prologix on %s:%d" % (ip, port)
            )
        self.opened_port = port
        self.opened_ip = ip
        return self

    def close(self):
        self.socket.close()


class gpib_eth(object):
    """WARNING: I modified the names of this file and the classes to make it
    less ambiguous -- this probably breaks a lot of stuff -- see the
    appropriate git commit"""

    def __init__(self, prologix_instance, address, eos=0):
        """Initialize a GPIB instrument

        Parameters
        ==========
        prologix: a prologix_connection instance
            Both the TCP connection to the prologix_instance device and a
            record of which instrument we are "facing".
        address: int
            the GPIB address
        """
        if prologix_instance is None or not isinstance(
            prologix_instance, prologix_connection
        ):
            raise ValueError("you must specify a prologix_instance instance")
        # Switch for OS X
        self.flags = {}
        self.eos = eos
        self.address = address  # the GPIB address of the instrument for which
        #                         I have generated this instance of gpib_eth
        if address is None:
            raise ValueError(
                "you need to set the GPIB address (address=xxx)!!!!"
            )
        self.prologix_instance = prologix_instance
        self.socket = self.prologix_instance.socket
        self.setaddr()

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception_value, traceback):
        self.close()
        return

    def close(self):
        self.prologix_instance.current_address = None

    def setaddr(self):
        if self.prologix_instance.current_address != self.address:
            self.socket.send(
                ("++addr " + str(self.address) + "\r").encode("utf-8")
            )
            self.prologix_instance.current_address = self.address
        if self.prologix_instance.current_eos != self.eos:
            self.socket.send(("++eos " + str(self.eos) + "\r").encode("utf-8"))
            self.prologix_instance.current_eos = self.eos

    def readandchop(self, complete=False):  # unique to the ethernet one
        self.setaddr()
        self.socket.settimeout(5)
        try:
            # {{{ Opt in to bounded LF framing for ASCII measurements.
            #     A numeric TCP fragment must not become a power reading.
            # CODEX: again, this was NOT needed before, and seems very
            #        instrument-specific!!!  Why do we suddenly need
            #        this??? it seems FAR more likely that you were
            #        hacking to deal with a deeper underlying problem!!
            if complete:
                deadline = time.monotonic() + 5
                response = bytearray()
                while len(response) < 1024:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Incomplete GPIB line")
                    self.socket.settimeout(remaining)
                    chunk = self.socket.recv(1)
                    if not chunk:
                        raise ConnectionError("GPIB connection closed")
                    response.extend(chunk)
                    if chunk == b"\n":
                        return response.decode("ascii").rstrip("\r\n")
                raise ValueError("GPIB line exceeds 1024 bytes")
            # }}}
            retval = self.socket.recv(1024).decode(
                "utf-8"
            )  # get rid of dos newline
        except TimeoutError:
            raise TimeoutError(
                "I hit a timeout when trying to receive -- ip is"
                f" {self.prologix_instance.requested_ip}, GPIB address"
                f" {self.address}"
            )
        finally:
            # CODEX: related to the above BS.  I will almostly definitely
            #         not approve this in the PR.
            if complete:
                self.socket.settimeout(5)
        while (retval[-1] == "\r") or (
            retval[-1] == "\n"
        ):  # there should be a function for this (i.e. chop, etc)!
            retval = retval[:-1]
        return retval

    def readline(self, complete=False):
        # CODEX: MORE BS!!!
        """Read ASCII data; complete=True requires LF within five seconds."""
        self.setaddr()
        if complete:
            self.socket.sendall(b"++read 10\r")
        else:
            self.socket.send(("++read 10" + "\r").encode("utf-8"))
        return self.readandchop(complete=complete)

    def read(self):
        self.setaddr()
        self.socket.send(("++read eoi" + "\r").encode("utf-8"))
        return self.readandchop()

    def write(self, gpibstr):
        self.setaddr()
        self.socket.send((gpibstr + "\r").encode("ASCII"))

    def respond(self, gpibstr, printstr="%s", lines=1):
        self.write(gpibstr)
        # print printstr % self.readline()
        if lines > 1:
            retval = []
            for j in range(lines):
                retval.append(self.readline())
            return tuple(retval)
        else:
            return self.readline()

    # {{{ Functions for Newer Tek Scope
    def tek_query_var(self, varname):
        self.write(varname + "?")
        temp = self.read()
        temp = temp[
            len(varname) + 2 : -1
        ]  # remove initial space and trailing \n
        if temp[0] == '"':
            return temp[1:-1]
        else:
            return np.double(temp)

    def tek_get_curve(self):
        self.setaddr()
        y_unit = self.tek_query_var("WFMP:YUN")
        y_mult = self.tek_query_var("WFMP:YMU")
        y_offset = self.tek_query_var("WFMP:YOF")
        dx = self.tek_query_var("WFMP:XIN")
        x_unit = self.tek_query_var("WFMP:XUN")
        # print y_mult,y_unit,y_offset,dx,x_unit
        self.write("CURV?")
        self.setaddr()
        time.sleep(0.1)
        self.serial.write("++read eoi" + "\r")
        header_string = self.serial.read(8)
        print("'" + header_string + "'\n")
        print("reading length of length: " + header_string[-1])
        curve_length = self.serial.read(int(header_string[-1]))
        print("reading curve of length: " + curve_length)
        x = header_string[0 : int(curve_length)] * dx
        return (
            x_unit,
            y_unit,
            x,
            y_offset
            + y_mult
            * np.array(
                np.unpack(
                    "%sb" % curve_length, self.serial.read(int(curve_length))
                )
            ),
        )

    # }}}

    # {{{ Functions for HP 54110D Digitizing Oscilloscope
    def hp_get_curve(self):
        # Acquire waveform
        self.write(":acquire:type normal")
        self.write(":digitize CHANNEL2")
        self.write(":waveform:source 2")
        self.write(":waveform:format ascii")

        self.write(":waveform:data?")

        self.write("++read eoi")
        wfrm = [int(x) for x in self.serial.readlines()]

        # Acquire preamble
        self.write(":waveform:preamble?")
        self.write("++read eoi")
        pra = self.serial.readline().split(",")
        print("pra='", pra, "'")
        try:
            format = int(pra[0])
            type = int(pra[1])
            points = int(pra[2])
            count = int(pra[3])
            logging.debug(
                "format=%d, type=%d, points=%d, count=%d"
                % (format, type, points, count)
            )

            xinc = float(pra[4])
            xorig = float(pra[5])
            xref = int(pra[6])

            yinc = float(pra[7])
            yorig = float(pra[8])
            yref = int(pra[9])

        except IndexError:
            print("Bad preamble recieved")
            exit(1)

        if points != len(wfrm):
            print(
                "WARNING: Received less points than specified in the preamble"
            )

        x = ((r_[0 : len(wfrm)] - xref) * xinc) + xorig
        y = ((np.array(wfrm) - yref) * yinc) + yorig

        # FIXME: No idea what x_unit and y_unit are for. They just get stowed
        #        in the matlab file so for now it's okay. /eazg
        return (1, 1, x, y)

    # }}}
