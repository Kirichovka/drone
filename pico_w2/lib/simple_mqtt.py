import usocket as socket
import ustruct as struct
from ubinascii import hexlify


class MQTTException(Exception):
    pass


class MQTTClient:
    def __init__(
        self,
        client_id,
        server,
        port=0,
        user=None,
        password=None,
        keepalive=0,
        ssl=False,
        ssl_params=None,
    ):
        if port == 0:
            port = 8883 if ssl else 1883
        self.client_id = client_id
        self.sock = None
        self.server = server
        self.port = port
        self.ssl = ssl
        self.ssl_params = ssl_params or {}
        self.pid = 0
        self.cb = None
        self.user = user
        self.password = password
        self.keepalive = keepalive

    def _send_str(self, value):
        self.sock.write(struct.pack("!H", len(value)))
        self.sock.write(value)

    def _read_exact(self, size):
        data = b""
        while len(data) < size:
            chunk = self.sock.read(size - len(data))
            if not chunk:
                raise MQTTException("connection closed")
            data += chunk
        return data

    def _recv_len(self):
        multiplier = 1
        value = 0
        while True:
            encoded = self._read_exact(1)[0]
            value += (encoded & 127) * multiplier
            if (encoded & 128) == 0:
                return value
            multiplier *= 128

    def set_callback(self, callback):
        self.cb = callback

    def connect(self, clean_session=True):
        self.sock = socket.socket()
        addr = socket.getaddrinfo(self.server, self.port)[0][-1]
        self.sock.connect(addr)
        if self.ssl:
            import ussl

            self.sock = ussl.wrap_socket(self.sock, **self.ssl_params)

        payload = bytearray()
        self._append_string(payload, b"MQTT")
        payload.append(4)
        flags = 2 if clean_session else 0
        if self.user:
            flags |= 0x80
            if self.password:
                flags |= 0x40
        payload.append(flags)
        payload.extend(struct.pack("!H", self.keepalive))
        self._append_string(payload, self.client_id)
        if self.user:
            self._append_string(payload, self.user)
            if self.password:
                self._append_string(payload, self.password)

        packet = bytearray([0x10])
        self._append_remaining_length(packet, len(payload))
        self.sock.write(packet)
        self.sock.write(payload)
        response = self._read_exact(4)
        if response[0] != 0x20 or response[1] != 0x02:
            raise MQTTException(response)
        if response[3] != 0:
            raise MQTTException(response[3])
        return response[2] & 1

    def _append_string(self, buffer, value):
        if isinstance(value, str):
            value = value.encode()
        buffer.extend(struct.pack("!H", len(value)))
        buffer.extend(value)

    def disconnect(self):
        if self.sock:
            self.sock.write(b"\xe0\0")
            self.sock.close()
            self.sock = None

    def ping(self):
        self.sock.write(b"\xc0\0")

    def publish(self, topic, msg, retain=False, qos=0):
        if isinstance(topic, str):
            topic = topic.encode()
        if isinstance(msg, str):
            msg = msg.encode()
        header = 0x30 | (qos << 1) | retain
        remaining = 2 + len(topic) + len(msg)
        packet = bytearray([header])
        self._append_remaining_length(packet, remaining)
        self.sock.write(packet)
        self._send_str(topic)
        self.sock.write(msg)

    def subscribe(self, topic, qos=0):
        if isinstance(topic, str):
            topic = topic.encode()
        self.pid += 1
        remaining = 2 + 2 + len(topic) + 1
        packet = bytearray([0x82])
        self._append_remaining_length(packet, remaining)
        packet.extend(struct.pack("!H", self.pid))
        packet.extend(struct.pack("!H", len(topic)))
        packet.extend(topic)
        packet.append(qos)
        self.sock.write(packet)
        response = self._read_exact(5)
        if response[0] != 0x90:
            raise MQTTException(response)

    def wait_msg(self):
        response = self.sock.read(1)
        if response is None:
            return None
        op = response[0]
        if op == 0xD0:
            self._read_exact(1)
            return None
        remaining = self._recv_len()
        if op & 0xF0 != 0x30:
            self._read_exact(remaining)
            return None
        topic_len = struct.unpack("!H", self._read_exact(2))[0]
        topic = self._read_exact(topic_len)
        msg = self._read_exact(remaining - topic_len - 2)
        if self.cb:
            self.cb(topic, msg)
        return topic, msg

    def check_msg(self):
        self.sock.setblocking(False)
        try:
            return self.wait_msg()
        except OSError:
            return None
        finally:
            self.sock.setblocking(True)

    def _append_remaining_length(self, packet, value):
        while True:
            encoded = value % 128
            value //= 128
            if value > 0:
                encoded |= 128
            packet.append(encoded)
            if value == 0:
                break


def unique_client_id(prefix="pico"):
    return b"%s-%s" % (prefix, hexlify(__import__("machine").unique_id()))
