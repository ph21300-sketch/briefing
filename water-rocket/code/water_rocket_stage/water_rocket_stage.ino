/*
 * 3단 분리 물로켓 - 단별 비행 컴퓨터 (Arduino Nano)
 * ------------------------------------------------------------
 * 같은 코드를 1단 / 2단 / 3단 나노에 각각 올리고, 아래 STAGE 값만 바꿔요.
 *
 *   1단: 연소 종료 #1 에서 2단 분리 + 최고점에서 낙하산
 *   2단: 연소 종료 #2 에서 3단 분리 + 최고점에서 낙하산
 *   3단: 분리 없음                 + 최고점에서 낙하산
 *
 * 필요한 라이브러리 (Arduino IDE > 라이브러리 매니저)
 *   - Adafruit BMP280 Library (의존 라이브러리 Adafruit Unified Sensor 같이 설치)
 *   - Servo, Wire, EEPROM 은 기본 내장
 *
 * 배선 (d11-wiring.svg 참고)
 *   MPU6050 : VCC-5V, GND, SCL-A5, SDA-A4
 *   BMP280  : VCC-3V3, GND, SCL-A5, SDA-A4
 *   분리 서보 신호 D9, 낙하산 서보 신호 D10, 부저 D8 (+), 내장 LED D13
 *
 * ⚠ 이 코드는 취미용 예제입니다. 반드시 지상 테스트(GROUND_TEST 1)로
 *   여러 번 확인한 뒤 실제 비행(GROUND_TEST 0)에 사용하세요.
 */

#include <Wire.h>
#include <Servo.h>
#include <EEPROM.h>
#include <Adafruit_BMP280.h>

// ===================== ① 단 번호 / 모드 설정 =====================
#define STAGE        1   // ← 1, 2, 3 중 하나로 바꿔서 업로드
#define GROUND_TEST  0   // 1 = 손으로 흔들어 보는 지상 테스트 모드, 0 = 실제 비행
#define DEBUG_SERIAL 1   // 1 = 시리얼 모니터(115200)로 상태 출력

// ===================== ② 센서 장착 방향 =====================
// MPU6050 보드의 어느 축이 '로켓 코(위)' 방향인지 설정.
// sensor_test 예제로 확인: 로켓을 똑바로 세웠을 때 +1.0g 근처가 나오는 축.
#define UP_AXIS   2     // 0 = X, 1 = Y, 2 = Z
#define UP_SIGN   1     // 그 축이 -1.0g 로 나오면 -1

// ===================== ③ 핀 =====================
const uint8_t PIN_SEP_SERVO   = 9;
const uint8_t PIN_CHUTE_SERVO = 10;
const uint8_t PIN_BUZZER      = 8;
const uint8_t PIN_LED         = 13;

// ===================== ④ 서보 각도 (직접 맞추기) =====================
const int SEP_LOCK_DEG      = 90;   // 핀이 링을 받치는 각도
const int SEP_RELEASE_DEG   = 10;   // 핀이 빠지는 각도
const int CHUTE_LOCK_DEG    = 90;   // 해치 잠금
const int CHUTE_RELEASE_DEG = 10;   // 해치 열림

// ===================== ⑤ 판단 기준값 =====================
#if GROUND_TEST
const float   BOOST_G          = 1.6;   // 손으로 '훅' 들어 올리는 정도
const float   COAST_G          = 0.3;   // 로켓을 옆으로 눕히면 0g 근처
const float   APOGEE_DROP_M    = 0.5;   // 50cm 내리면 '하강'으로 판단
const uint32_t CHUTE_MIN_MS    = 500;
const uint32_t CHUTE_BACKUP_MS = 6000;
const uint32_t LANDED_MS       = 10000;
#else
const float   BOOST_G          = 2.0;   // 발사: 축방향 가속도 > 2g
const float   COAST_G          = 0.3;   // 연소 종료: 축방향 가속도 < 0.3g
const float   APOGEE_DROP_M    = 2.0;   // 최고 고도에서 2m 내려오면 하강
const uint32_t CHUTE_MIN_MS    = 1000;  // 발사 후 1초 전에는 절대 낙하산 X
const uint32_t CHUTE_BACKUP_MS = 8000;  // 고도센서가 이상해도 8초엔 무조건 사출
const uint32_t LANDED_MS       = 20000; // 발사 20초 후 착지 모드
#endif
const uint32_t BOOST_CONFIRM_MS = 20;   // 2g 이상이 20ms 계속되면 분사 시작
const uint32_t COAST_CONFIRM_MS = 30;   // 0.3g 이하가 30ms 계속되면 연소 종료
const uint32_t MAX_BURN_MS      = 1200; // 분사가 이보다 길면 강제로 연소 종료 처리
const uint32_t SEP_DELAY_MS     = 50;   // 연소 종료 후 분리까지 대기
const uint32_t IGNITION_TIMEOUT_MS = 1500; // (2단) 아래 단 연소 종료 후 내 분사가 이 안에 없으면 분리 취소
const uint32_t PREARM_MS        = 10000;   // '똑바로 선 채 가만히' 10초가 이어져야 ARMED (거꾸로 조립하는 동안엔 절대 ARMED 안 됨)
const uint8_t  DESCENT_COUNT    = 5;       // 하강 판정을 5번 연속(약 250ms) 확인

// ===================== 단별 기능 =====================
#if STAGE == 1
const bool HAS_SEP = true;
#elif STAGE == 2
const bool HAS_SEP = true;
#else
const bool HAS_SEP = false;
#endif
const bool    HAS_CHUTE = true;
const uint8_t OWN_BOOST = STAGE;  // 내 단의 분사는 몇 번째 분사인가 (1단=1, 2단=2, 3단=3)

// ===================== 전역 상태 =====================
enum Phase { PREARM, ARMED, FLIGHT, LANDED };
Phase phase = PREARM;

Servo sepServo, chuteServo;
Adafruit_BMP280 bmp;
bool baroOk = false;
float groundHpa = 1013.25;

uint8_t  boostCount = 0;
bool     inBoost = false;
uint32_t highSince = 0, lowSince = 0, boostStart = 0;
uint32_t tBoot = 0, tLaunch = 0, tLastBurnout = 0, sepAt = 0;
bool     sepDone = false, sepAborted = false, chuteDone = false;

float    alt = 0, maxAlt = 0;
uint8_t  descendCnt = 0;
uint32_t lastBaroMs = 0;

// ------------------------------------------------------------------
void beep(uint16_t ms) { digitalWrite(PIN_BUZZER, HIGH); delay(ms); digitalWrite(PIN_BUZZER, LOW); }

void mpuWrite(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(0x68); Wire.write(reg); Wire.write(val); Wire.endTransmission();
}

bool mpuInit() {
  Wire.beginTransmission(0x68);
  if (Wire.endTransmission() != 0) return false;
  mpuWrite(0x6B, 0x00);   // 절전 해제
  mpuWrite(0x1C, 0x18);   // 가속도 범위 ±16g (2048 LSB/g)
  mpuWrite(0x1A, 0x03);   // 디지털 저역 필터 약 44Hz (진동 줄이기)
  return true;
}

// 로켓 '위' 방향 축의 가속도 [g]  (세워두면 +1.0, 자유낙하/관성비행이면 0 근처)
float readUpG() {
  Wire.beginTransmission(0x68); Wire.write(0x3B); Wire.endTransmission(false);
  Wire.requestFrom((uint8_t)0x68, (uint8_t)6);
  int16_t v[3];
  for (uint8_t i = 0; i < 3; i++) v[i] = (Wire.read() << 8) | Wire.read();
  return UP_SIGN * v[UP_AXIS] / 2048.0;
}

void fail(uint8_t code) {   // 센서 오류: code 횟수만큼 짧게 삐 → 반복
  while (true) {
    for (uint8_t i = 0; i < code; i++) { beep(80); delay(120); }
    delay(1000);
  }
}

// 최고 고도를 부저로 알려주기: 각 자릿수만큼 '삐', 0은 긴 '삐~'
void beepNumber(int n) {
  char buf[6]; itoa(n, buf, 10);
  for (char *c = buf; *c; c++) {
    uint8_t d = *c - '0';
    if (d == 0) beep(600);
    else for (uint8_t i = 0; i < d; i++) { beep(120); delay(200); }
    delay(800);
  }
}

// ------------------------------------------------------------------
void onBoostStart(uint32_t now) {
  if (phase == ARMED) { phase = FLIGHT; tLaunch = now; }
  digitalWrite(PIN_LED, HIGH);
}

void onBurnout(uint8_t n, uint32_t now) {
  tLastBurnout = now;
  digitalWrite(PIN_LED, LOW);
  if (HAS_SEP && !sepDone && !sepAborted && n == OWN_BOOST) {
    sepAt = now + SEP_DELAY_MS;   // 잠깐 뒤 분리 예약
  }
}

void doSeparation() {
  sepServo.write(SEP_RELEASE_DEG);
  sepDone = true; sepAt = 0;
}

void doChute() {
  chuteServo.write(CHUTE_RELEASE_DEG);
  chuteDone = true;
}

// ------------------------------------------------------------------
void setup() {
  pinMode(PIN_BUZZER, OUTPUT); pinMode(PIN_LED, OUTPUT);
#if DEBUG_SERIAL
  Serial.begin(115200);
  Serial.print(F("STAGE ")); Serial.print(STAGE);
  Serial.println(GROUND_TEST ? F("  [GROUND TEST]") : F("  [FLIGHT]"));
  int last; EEPROM.get(0, last);
  Serial.print(F("지난 비행 최고 고도(m): ")); Serial.println(last);
#endif
  Wire.begin(); Wire.setClock(400000);

  // 서보부터 잠금 위치로
  if (HAS_SEP) { sepServo.attach(PIN_SEP_SERVO); sepServo.write(SEP_LOCK_DEG); }
  if (HAS_CHUTE) { chuteServo.attach(PIN_CHUTE_SERVO); chuteServo.write(CHUTE_LOCK_DEG); }

  if (!mpuInit()) fail(2);                         // 삐삐 반복 = MPU6050 문제
  baroOk = bmp.begin(0x76) || bmp.begin(0x77);
  if (baroOk) {
    bmp.setSampling(Adafruit_BMP280::MODE_NORMAL, Adafruit_BMP280::SAMPLING_X2,
                    Adafruit_BMP280::SAMPLING_X16, Adafruit_BMP280::FILTER_X4,
                    Adafruit_BMP280::STANDBY_MS_1);
    delay(100);
    float sum = 0;
    for (uint8_t i = 0; i < 20; i++) { sum += bmp.readPressure(); delay(20); }
    groundHpa = sum / 20.0 / 100.0;               // 지금 이 자리 = 고도 0m
  } else {
    beep(80); delay(120); beep(80); delay(120); beep(80);  // 삐삐삐 = 고도센서 없음 (8초 타이머만 사용)
    delay(500);
  }
  tBoot = millis();
  beep(60);
}

// ------------------------------------------------------------------
void loop() {
  uint32_t now = millis();
  float g = readUpG();

  // ---------- PREARM: 조립 시간 ----------
  if (phase == PREARM) {
    // 로켓이 똑바로 서서(약 +1g) 가만히 있을 때만 시간을 셈. 기울이거나 뒤집으면 처음부터 다시.
    static uint32_t uprightSince = 0;
    if (g > 0.8 && g < 1.2) { if (!uprightSince) uprightSince = now; }
    else uprightSince = 0;
    digitalWrite(PIN_LED, (now / 500) % 2);       // 준비 중: LED 깜빡임
    if (uprightSince && now - uprightSince > PREARM_MS) { phase = ARMED; digitalWrite(PIN_LED, LOW); beep(700); }
#if DEBUG_SERIAL
    static uint32_t lastPrint = 0;
    if (now - lastPrint > 200) { lastPrint = now; Serial.print(F("upG=")); Serial.println(g, 2); }
#endif
    return;
  }

  // ---------- 고도 읽기 (50ms마다) ----------
  if (baroOk && now - lastBaroMs >= 50) {
    lastBaroMs = now;
    alt = bmp.readAltitude(groundHpa);
    if (phase == FLIGHT) {
      if (alt > maxAlt) { maxAlt = alt; descendCnt = 0; }
      else if (alt < maxAlt - APOGEE_DROP_M) { if (descendCnt < 255) descendCnt++; }
      else descendCnt = 0;
    }
  }

  if (phase == LANDED) {           // 착지 후: 4초마다 위치 알림, 15초마다 고도 알림
    static uint32_t lastReport = 0, lastChirp = 0;
    if (now - lastReport > 15000) { lastReport = now; lastChirp = millis(); beepNumber((int)(maxAlt + 0.5)); }
    else if (now - lastChirp > 4000) { lastChirp = now; beep(30); }
    return;
  }

  // ---------- 분사 시작 / 연소 종료 감지 ----------
  if (!inBoost) {
    if (g > BOOST_G) {
      if (!highSince) highSince = now;
      if (now - highSince >= BOOST_CONFIRM_MS) {
        inBoost = true; boostCount++; boostStart = highSince; lowSince = 0;
        onBoostStart(now);
#if DEBUG_SERIAL
        Serial.print(F("BOOST #")); Serial.println(boostCount);
#endif
      }
    } else highSince = 0;
  } else {
    bool burnout = false;
    if (g < COAST_G) {
      if (!lowSince) lowSince = now;
      if (now - lowSince >= COAST_CONFIRM_MS) burnout = true;
    } else lowSince = 0;
    if (now - boostStart > MAX_BURN_MS) burnout = true;
    if (burnout) {
      inBoost = false; highSince = 0;
      onBurnout(boostCount, now);
#if DEBUG_SERIAL
      Serial.print(F("BURNOUT #")); Serial.println(boostCount);
#endif
    }
  }

  if (phase != FLIGHT) return;

  // ---------- 단 분리 ----------
  if (sepAt && now >= sepAt) {
    doSeparation();
#if DEBUG_SERIAL
    Serial.println(F(">>> SEPARATION"));
#endif
  }
  // 내 분사가 정해진 시간 안에 안 오면(점화 실패 등) 분리 취소 → 위 단 보호
  if (HAS_SEP && !sepDone && !sepAborted && !inBoost && !sepAt &&
      boostCount < OWN_BOOST && tLastBurnout && now - tLastBurnout > IGNITION_TIMEOUT_MS) {
    sepAborted = true;
#if DEBUG_SERIAL
    Serial.println(F("SEPARATION ABORTED"));
#endif
  }

  // ---------- 낙하산 ----------
  if (HAS_CHUTE && !chuteDone) {
    bool sepSettled = !HAS_SEP || sepDone || sepAborted;           // 분리 전에는 해치 열지 않기
    bool descending = baroOk && descendCnt >= DESCENT_COUNT;
    bool backup     = now - tLaunch > CHUTE_BACKUP_MS;
    if ((sepSettled && !inBoost && descending && now - tLaunch > CHUTE_MIN_MS) || backup) {
      doChute();
#if DEBUG_SERIAL
      Serial.print(F(">>> CHUTE  maxAlt=")); Serial.println(maxAlt, 1);
#endif
    }
  }

  // ---------- 착지 ----------
  if (now - tLaunch > LANDED_MS) {
    phase = LANDED;
    int m = (int)(maxAlt + 0.5);
    EEPROM.put(0, m);              // 다음에 전원 켜면 시리얼로 확인 가능
#if DEBUG_SERIAL
    Serial.print(F("LANDED. 최고 고도(m) = ")); Serial.println(m);
#endif
  }
}
