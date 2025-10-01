from collections import deque
import threading

class FrameBuffer:
    def __init__(self, maxsize=30):
        self.buffer = deque(maxlen=maxsize)
        self.lock = threading.Lock()

    def put(self, item):
        with self.lock:
            self.buffer.clear()
            self.buffer.append(item)

    def get_latest(self):
        with self.lock:
            if self.buffer:
                return self.buffer[-1]
            else:
                return None

    def get_all(self):
        with self.lock:
            items = list(self.buffer)
            self.buffer.clear()
            return items
    
    def pop_old_but_keep_last(self):
        with self.lock:
            if len(self.buffer) <= 1:
                return
            last = self.buffer[-1]
            self.buffer.clear()
            self.buffer.append(last)

    def is_empty(self):
        with self.lock:
            return len(self.buffer) == 0
