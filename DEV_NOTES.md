To run simulator on the PC.

Run this to simulate mock pins

$env:GPIOZERO_PIN_FACTORY = "mock"


Then do:
cd web
uvicorn main:app --host 0.0.0.0 --port 8000 