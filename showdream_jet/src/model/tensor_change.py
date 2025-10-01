from ultralytics import YOLO

model_dir = "best_2_0_1_1.pt"

YOLO(model_dir).export(format="engine", imgsz=640, device=0, half=True, workspace=2048)
