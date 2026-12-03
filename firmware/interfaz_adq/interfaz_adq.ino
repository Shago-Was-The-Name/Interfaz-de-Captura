// Firmware de adquisición EMG + FMG (ESP32, Arduino IDE)
// Muestrea 2 canales ADC1 a frecuencia fija (esp_timer) y los envía por serial USB.
// Formato por línea (texto): n,t_us,emg,fmg
//   emg a 1000 Hz en todas las líneas; fmg a 200 Hz (vacío en las demás).
//   n     = contador de muestras (detecta pérdidas)
//   t_us  = micros() al momento del muestreo
//   emg   = lectura ADC cruda (0-4095), salida del filtro de envolvente
//   fmg   = lectura ADC cruda (0-4095), salida del seguidor del FSR402

#include "esp_timer.h"

// ---- Parámetros editables ----
const int PIN_EMG = 34;          // ADC1_CH6 (solo entrada)
const int PIN_FMG = 35;          // ADC1_CH7 (solo entrada)
const uint32_t FS_EMG_HZ = 1000;
const uint32_t FS_FMG_HZ = 200;
const uint32_t FMG_DIV = FS_EMG_HZ / FS_FMG_HZ;  // = 5: FMG se lee 1 de cada 5 ticks
const uint32_t BAUD = 921600;
// ------------------------------

static_assert(FS_EMG_HZ % FS_FMG_HZ == 0, "FS_EMG_HZ debe ser múltiplo de FS_FMG_HZ");
struct Sample { uint32_t n; uint32_t t_us; uint16_t emg; uint16_t fmg; bool hasFmg; };
QueueHandle_t q;
volatile uint32_t counter = 0;
volatile uint32_t dropped = 0;

void IRAM_ATTR onTimer(void*) {
  Sample s;
  s.n = counter++;
  s.t_us = (uint32_t)esp_timer_get_time();
  s.emg = analogRead(PIN_EMG);
  s.hasFmg = (s.n % FMG_DIV == 0);
  s.fmg = s.hasFmg ? analogRead(PIN_FMG) : 0;
  if (xQueueSend(q, &s, 0) != pdTRUE) dropped++;
}

void setup() {
  Serial.begin(BAUD);
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_EMG, ADC_11db);   // rango ~0-3,1 V
  analogSetPinAttenuation(PIN_FMG, ADC_11db);
  q = xQueueCreate(512, sizeof(Sample));        // a 1 kHz, 512 = ~0,5 s de colchón

  esp_timer_create_args_t args = {};
  args.callback = &onTimer;
  args.name = "adq";
  esp_timer_handle_t timer;
  esp_timer_create(&args, &timer);
  esp_timer_start_periodic(timer, 1000000UL / FS_EMG_HZ);
}

void loop() {
  Sample s;
  while (xQueueReceive(q, &s, pdMS_TO_TICKS(10)) == pdTRUE) {
    char buf[48];
    int len;
    if (s.hasFmg) len = snprintf(buf, sizeof(buf), "%lu,%lu,%u,%u\n", s.n, s.t_us, s.emg, s.fmg);
    else          len = snprintf(buf, sizeof(buf), "%lu,%lu,%u,\n",   s.n, s.t_us, s.emg);
    Serial.write((uint8_t*)buf, len);
  }
}
