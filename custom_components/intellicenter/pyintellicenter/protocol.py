"""Protocol for communicating with a Pentair system."""

import asyncio
import codecs
import json
import logging
from queue import SimpleQueue
import time

_LOGGER = logging.getLogger(__name__)
# _LOGGER.setLevel(logging.DEBUG)

# ---------------------------------------------------------------------------


MAX_QUEUE_SECONDS = 10.0


class ICProtocol(asyncio.Protocol):
    """The ICProtocol handles the low level protocol with a Pentair system.

    In particular, it takes care of the following:
    - generating unique msg ids for outgoing requests
    - receiving data from the transport and combining it into a proper json object
    - managing a 'only-one-request-out-one-the-wire' policy
    this is more a "works better that way" thand a real requirement as far as know

    Checking that the connection is still alive is done by the controller
    (see BaseController._keepAlive).
    """

    def __init__(self, controller):
        """Initialize a protocol for a IntelliCenter system."""

        self._controller = controller

        self._transport = None

        # counter used to generate messageIDs
        self._msgID = 1

        # buffer used to accumulate data received before splitting into lines
        self._lineBuffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._aborted = False

        # when (time.monotonic()) the system last answered one of our requests,
        # whether or not the answer could be matched to its request
        # (notifications don't count: the system can push updates while our
        # requests go unanswered)
        self.lastResponse = None

        # state variable and queue for flow control
        # see sendRequest and responseReceived for details
        self._out_pending = 0
        self._out_queue = SimpleQueue()

        # and the number of unacknowledgged ping issued
        self._num_unacked_pings = 0

    def connection_made(self, transport):
        """Handle the callback for a successful connection."""

        self._transport = transport
        self._msgID = 1

        # and notify our controller that we are ready!
        self._controller.connection_made(self, transport)

    def connection_lost(self, exc):
        """Handle the callback for connection lost."""

        if self._controller:
            self._controller.connection_lost(exc)

    def detach(self):
        """Stop forwarding anything to the controller.

        Used when the controller abandons this connection, so that late events
        from it cannot affect a newer connection.
        """
        self._controller = None

    def data_received(self, data) -> None:
        """Handle the callback for data received."""

        data = self._decoder.decode(data)
        _LOGGER.debug(f"PROTOCOL: received from transport: {data}")

        # "packets" from Pentair are organized by lines: process every complete
        # line as soon as it arrives and keep a trailing partial one for later.
        # (A chunk can end in the middle of a message: waiting for the whole
        # buffer to end with a line break held back the complete messages in
        # front of it, including responses the flow control was waiting for.)
        *lines, self._lineBuffer = (self._lineBuffer + data).split("\r\n")

        for line in lines:
            if line:
                self.processMessage(line)

    def sendCmd(self, cmd: str, extra: dict = None) -> str:
        """Send a command and return a generated msg id."""
        msg_id = str(self._msgID)
        dict = {"messageID": msg_id, "command": cmd}
        if extra:
            dict.update(extra)
        self._msgID = self._msgID + 1
        packet = json.dumps(dict)
        self.sendRequest(packet, control=cmd.upper() == "SETPARAMLIST")

        return str(msg_id)

    def _writeToTransport(self, request):
        _LOGGER.debug(
            f"PROTOCOL: writing to transport: (size {len(request)}): {request}"
        )
        self._transport.write(request.encode())

    def sendRequest(self, request: str, *, control: bool = False) -> None:
        """Either send the request to the wire or queue it for later."""

        # IntelliCenter seems to struggle to parse requests coming too fast
        # so we throttle back to one request on the wire at a time
        # see responseReceived() for the other side of the flow control

        if self._aborted:
            raise ConnectionError("IntelliCenter connection is closing")
        self._out_pending += 1
        if self._out_pending == 1:
            self._writeToTransport(request)
        else:
            deadline = time.monotonic() + MAX_QUEUE_SECONDS if control else None
            self._out_queue.put((request, deadline))

    def responseReceived(self) -> None:
        """Advance the queue without releasing stale controls after a stall."""
        if self._aborted or not self._out_pending:
            return
        self._out_pending -= 1
        if self._out_queue.empty():
            return
        request, deadline = self._out_queue.get()
        if deadline is not None and time.monotonic() >= deadline:
            # Do not skip one step in an ordered sequence and run its successors.
            # connection_lost fails remaining waiters and initiates recovery.
            _LOGGER.warning("Queued control expired, discarding pending requests")
            self._aborted = True
            self._out_queue = SimpleQueue()
            self._out_pending = 0
            self._transport.abort()
            return
        self._writeToTransport(request)

    def processMessage(self, message: str) -> None:
        """Process a given message from IntelliCenter."""

        _LOGGER.debug(f"PROTOCOL: processMessage {message}")

        if self._aborted or not self._controller:
            return

        # if message is 'pong', response for a previous 'ping'
        # do nothing except noting a response was received
        if message == "pong":
            self.lastResponse = time.monotonic()
            self.responseReceived()
            self._num_unacked_pings -= 1
            _LOGGER.debug("ping acknowledged")
            return

        # a number of issues could be happening in this code section
        # let's wrap the whole thing in a broad catch statement

        try:
            # the message is excepted to be a JSON object

            msg = json.loads(message)

            # with a minimum of a messageID and a command
            # NOTE: there seems to be a bug in IntelliCenter where
            # the message_id is different from the one matching the request
            # if an error occurred.. therefore the message_id is not really used

            msg_id = msg["messageID"]
            command = msg["command"]
            response = msg.get("response")

            # the response field is only present when the message is a response to
            # a request (as opposed to a 'notification')
            # if so, we also not that a response was received
            if response:
                self.lastResponse = time.monotonic()
                self.responseReceived()

            # let's pass our message back to the controller for handling its semantic...
            self._controller.receivedMessage(msg_id, command, response, msg)

        except Exception as err:
            _LOGGER.error(f"PROTOCOL: exception while receiving message {err}")
