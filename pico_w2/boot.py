import machine


try:
    led = machine.Pin("LED", machine.Pin.OUT)
    led.off()
except Exception:
    pass
