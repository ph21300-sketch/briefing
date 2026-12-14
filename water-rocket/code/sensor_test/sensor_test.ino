/*
 * 센서 · 서보 확인용 테스트 코드 (비행용 아님)
 * 시리얼 모니터 115200 bps 로 열고 사용하세요.
 *
 *  - 0.2초마다 X/Y/Z 가속도[g]와 고도[m] 출력
 *    → 로켓(보드)을 '코가 위'로 세웠을 때 +1.0 근처가 나오는 축이 UP_AXIS 입니다.
 *      -1.0 이 나오면 UP_SIGN = -1
 *  - 시리얼 입력 명령
 *      l : 분리 서보 잠금(90°)     r : 분리 서보 해제(10°)
 *      c : 낙하산 서보 잠금(90°)   o : 낙하산 서보 열림(10°)
 *      b : 부저 테스트
 */
#include <Wire.h>
#include <Servo.h>
#include <Adafruit_BMP280.h>

Servo sepServo, chuteServo;
Adafruit_BMP280 bmp;
bool baroOk = false;
float groundHpa = 1013.25;

void setup() {
  Serial.begin(115200);
  pinMode(8, OUTPUT);
  Wire.begin();
  Wire.beginTransmission(0x68); Wire.write(0x6B); Wire.write(0); Wire.endTransmission();
  Wire.beginTransmission(0x68); Wire.write(0x1C); Wire.write(0x18); Wire.endTransmission();
  baroOk = bmp.begin(0x76) || bmp.begin(0x77);
  if (baroOk) { delay(100); groundHpa = bmp.readPressure() / 100.0; }
  Serial.println(baroOk ? F("BMP280 OK") : F("BMP280 없음 (배선/주소 확인)"));
  sepServo.attach(9); chuteServo.attach(10);
  sepServo.write(90); chuteServo.write(90);
}

void loop() {
  Wire.beginTransmission(0x68); Wire.write(0x3B); Wire.endTransmission(false);
  Wire.requestFrom((uint8_t)0x68, (uint8_t)6);
  int16_t v[3];
  for (uint8_t i = 0; i < 3; i++) v[i] = (Wire.read() << 8) | Wire.read();
  Serial.print(F("X=")); Serial.print(v[0] / 2048.0, 2);
  Serial.print(F("  Y=")); Serial.print(v[1] / 2048.0, 2);
  Serial.print(F("  Z=")); Serial.print(v[2] / 2048.0, 2);
  if (baroOk) { Serial.print(F("   고도=")); Serial.print(bmp.readAltitude(groundHpa), 2); Serial.print(F("m")); }
  Serial.println();

  while (Serial.available()) {
    char c = Serial.read();
    if (c == 'l') sepServo.write(90);
    if (c == 'r') sepServo.write(10);
    if (c == 'c') chuteServo.write(90);
    if (c == 'o') chuteServo.write(10);
    if (c == 'b') { digitalWrite(8, HIGH); delay(300); digitalWrite(8, LOW); }
  }
  delay(200);
}
