# =========================================================
# YOLO + BARCODE + 2 SERVO + FIRESTORE (TOTAL FIXED VERSION)
# แก้ไข: กล้องไม่ค้าง + ไม่นับถี่ + มีสถานะบอกให้วางขวด
# =========================================================

import time
import serial
import cv2
import firebase_admin
from firebase_admin import credentials, firestore
from ultralytics import YOLO
import threading

# ===============================
# 1. CONFIGURATION
# ===============================
COM_PORT = "COM3"
BAUD_RATE = 9600
CAM_ID = 0
MODEL_PATH = "yolo11n.pt"

BOTTLE_CLASS_ID = 39
YOLO_CONFIDENCE = 0.5

# --- ระบบป้องกันการจับถี่และหน่วงเวลา ---
DETECT_COOLDOWN = 3.5       # พักระบบ 3.5 วินาทีหลังนับขวดสำเร็จ
REQUIRED_STREAK = 2        # ต้องเจอขวดติดต่อกัน 2 เฟรมถึงจะทำงาน
FRAME_SKIP = 2             # ประมวลผล YOLO ทุกๆ 2 เฟรมเพื่อความลื่นไหล
SESSION_TIMEOUT = 30       # ปิดเซสชั่นถ้าไม่มีการเคลื่อนไหวใน 30 วิ

# ===============================
# 2. FIREBASE INITIALIZE
# ===============================
cred = credentials.Certificate(r"c:\Users\Asus\Desktop\new app scan\08_Config\serviceAccountKey.json")
if not firebase_admin._apps:
    firebase_admin.initialize_app(cred)
db = firestore.client()
print("✅ Firebase Connected")

# ===============================
# 3. ARDUINO SETUP
# ===============================
try:
    arduino = serial.Serial(COM_PORT, BAUD_RATE, timeout=1)
    time.sleep(2)
    print("✅ Arduino Connected")
except:
    print("⚠️ Warning: Arduino not found! (Check COM Port)")

def send_cmd(cmd):
    if 'arduino' in globals():
        arduino.write(f"{cmd}\n".encode())

# ===============================
# 4. FIRESTORE WORKER (SAFE VERSION)
# ===============================
def db_update_task(student_id, confidence):
    try:
        user_ref = db.collection("users").document(student_id)

        # สร้าง document ถ้ายังไม่มี
        user_ref.set({
            "studentId": student_id,
            "score": firestore.Increment(1),
            "totalBottles": firestore.Increment(1),
            "updatedAt": firestore.SERVER_TIMESTAMP
        }, merge=True)

        # log bottle (ไม่กระทบ dashboard)
        db.collection("bottles").add({
            "studentId": student_id,
            "confidence": float(confidence),
            "timestamp": firestore.SERVER_TIMESTAMP
        })

        print(f"☁️ FIRESTORE OK | {student_id} +1")

    except Exception as e:
        print(f"❌ FIRESTORE FAILED:", e)


def write_bottle_async(student_id, confidence):
    threading.Thread(
        target=db_update_task,
        args=(student_id, confidence),
        daemon=True
    ).start()

# ===============================
# 5. MAIN SESSION LOGIC
# ===============================
model = YOLO(MODEL_PATH)

def start_session(student_id):
    cap = cv2.VideoCapture(CAM_ID, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print("❌ Cannot open camera")
        return

    send_cmd("INLET_OPEN")
    
    last_activity = time.time()
    cooldown_until = 0
    show_success_until = 0
    streak_count = 0
    frame_count = 0

    print(f"🔓 Session Start: {student_id}")

    try:
        while True:
            ret, frame = cap.read()
            if not ret: break
            
            frame_count += 1
            current_time = time.time()
            
            # กำหนดค่าเริ่มต้นของสถานะ
            status_text = "READY - SHOW BOTTLE"
            status_color = (0, 255, 0) # เขียว

            # --- ตรวจสอบสถานะปัจจุบัน ---
            if current_time < show_success_until:
                # จังหวะที่มอเตอร์หมุน และบอกให้คนวางขวด
                status_text = "SUCCESS! PLEASE RELEASE"
                status_color = (255, 255, 0) # ฟ้าอมเขียว
            elif current_time < cooldown_until:
                # จังหวะพักเครื่อง เคลียร์ขวดลงถัง
                status_text = "WAITING / PROCESSING..."
                status_color = (0, 165, 255) # ส้ม
            elif frame_count % FRAME_SKIP == 0:
                # จังหวะตรวจจับปกติ
                results = model.predict(source=frame, conf=YOLO_CONFIDENCE, device="cpu", verbose=False)
                found_in_frame = False
                
                for r in results:
                    for box in r.boxes:
                        if int(box.cls[0]) == BOTTLE_CLASS_ID:
                            found_in_frame = True
                            conf = float(box.conf[0])
                            # วาดกรอบตรวจจับ
                            x1, y1, x2, y2 = map(int, box.xyxy[0])
                            cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 0, 0), 2)
                            break
                
                if found_in_frame:
                    streak_count += 1
                    status_text = f"ANALYZING... ({streak_count})"
                    status_color = (255, 255, 255) # ขาว
                else:
                    streak_count = 0

                # --- เมื่อตรวจจับสำเร็จ (CONFIRMED) ---
                if streak_count >= REQUIRED_STREAK:
                    # 1. สั่ง Hardware ทันที
                    send_cmd("90") # เปิด Servo ช่องทิ้ง
                    send_cmd("SORT_PLASTIC")
                    
                    # 2. อัปเดต DB แบบเบื้องหลัง (Thread) กล้องจะไม่ค้าง
                    print("📤 Sending score to Firestore...")
                    write_bottle_async(student_id, conf)

                    
                    # 3. ตั้งเวลาหน่วงและสถานะ
                    show_success_until = current_time + 1.5   # โชว์คำว่า "ให้วาง" 1.5 วินาที
                    cooldown_until = current_time + DETECT_COOLDOWN # ล็อคการตรวจจับ 3.5 วินาที
                    
                    streak_count = 0
                    last_activity = current_time
                    print("🎯 Bottle Detected & Action Sent")

            # --- วาด UI บนหน้าจอ ---
            # แถบพื้นหลังดำด้านบน
            cv2.rectangle(frame, (0, 0), (frame.shape[1], 80), (0, 0, 0), -1)
            
            # แสดงสถานะ
            font_scale = 0.9 if "SUCCESS" in status_text else 0.7
            cv2.putText(frame, f"STATUS: {status_text}", (20, 35), 
                        cv2.FONT_HERSHEY_SIMPLEX, font_scale, status_color, 2)
            cv2.putText(frame, f"USER: {student_id}", (20, 65), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1)

            cv2.imshow("Smart Trash Bin UI", frame)

            # เช็คทางออก: กด q หรือไม่มีคนใช้นานเกิน 30 วิ
            if cv2.waitKey(1) & 0xFF == ord('q') or (current_time - last_activity > SESSION_TIMEOUT):
                break

    finally:
        send_cmd("0") # ปิด Servo
        send_cmd("INLET_LOCK")
        cap.release()
        cv2.destroyAllWindows()
        print("🔒 Session Closed")

# ===============================
# 6. MAIN ENTRY POINT
# ===============================
try:
    print("\n" + "="*30)
    print("📦 SYSTEM READY FOR BARCODE")
    print("="*30)
    while True:
        sid = input("\nSCAN ID TO START: ").strip()
        if sid:
            start_session(sid)
except KeyboardInterrupt:
    if 'arduino' in globals():
        arduino.close()
    print("\n👋 Program Terminated")