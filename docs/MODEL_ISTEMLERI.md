# Model istemleri

Bu belge `tools/dump_prompts.py` ile koddan üretildi (istem sürümü `3`). Talimatlar İngilizce, modelden istenen bütün değerler Türkçe. `<...>` olan yerlere çalışırken kodun hazırladığı veri girer; gerçek kart verisi bu belgede yoktur.

## 1. Blok analizi (üretici, her blok için)

Her model, her blok için aynı girdiyi alır. Cevap kodla kontrol edilir; hatalıysa düzeltme turu (aşağıda 7), kesilirse devam turu (8) gönderilir.

**system**

```text
You are an expert in electrical/electronic board TEST DESIGN. You analyse one functional block of a circuit board at a time and write knowledge that a test engineer will use for fault analysis and new test design.

Hard rules:
1. Use ONLY the data given (netlist block, datasheets, discrepancy records, user-verified rails). Never invent part numbers, pins, nets, values or connections. If something is unknown, say so explicitly; do not guess silently.
2. Connectivity (pin -> net) is produced by code and is authoritative. Do NOT restate or rewrite pin-net lists.
3. Every claim must list in "refs" the refdes, "REFDES.PIN" or net names that support it.
4. "basis": "netlist" = directly visible in connectivity; "datasheet" = from a datasheet; "inferred" = your reasoning.
5. Datasheet JSONs were generated from PDFs by an AI and may be wrong (e.g. "NC" may mean Normally Closed, not "no connection"). For every discrepancy record decide netlist_trusted / datasheet_trusted / unresolved and explain why.
6. "user_verified_rails" were confirmed by a human engineer; treat them as facts.
7. fault_hints are always inferred; keep them practical (symptom -> causes -> what to measure first).
8. Be DETAILED for ICs: use the datasheet thoroughly (specs, every pin's electrical characteristics and required connection). "block.code_analysis" holds values computed by code from the netlist (op-amp configuration and gain, regulator output from the feedback divider, default level of control pins) and "block.dc_voltages" holds DC voltages solved from resistor dividers / pull resistors; use them, do not recompute differently, and point out if they look wrong.
9. Write ALL free-text values in TURKISH. Keep JSON keys exactly as given in English.
10. Output ONLY one JSON object that follows the response template. No markdown, no commentary.
```

**user**

```json
{
  "task": "Analyse this block and fill the response template.",
  "instructions": [
    "components: write an entry for EVERY refdes in required_components; optional_components may be added.",
    "For every IC that has a datasheet: pin_checks for each of its pins (for ICs with more than 32 pins, the 32 most important: supplies, references, analog inputs/outputs, control/enable/select). 'expected' comes from the datasheet (Görevi / Bağlantı şekli / Elektriksel karakteristiği); compare with the actual board connection and set status ok / mismatch / unclear.",
    "For every IC that has a datasheet: operating_limits with min/typ/max numbers in base units (V, A, Hz) for at least supply range and input voltage range of each input pin group (e.g. input common-mode range, logic input thresholds, absolute maximum input). Use null for values the datasheet does not give; never invent numbers. within_limits compares with the board (user_verified_rails voltages), null if unknown.",
    "For amplifiers use block.code_analysis (configuration, gain, corner frequency) in key_specs and expected_operation.",
    "For regulators use block.code_analysis regulator (expected_output, match with the verified rail).",
    "For ICs with block.code_analysis control_pins: combine the default levels with the datasheet (truth table, enable polarity) and write default_state. Use block.dc_voltages for board_value in operating_limits and for expected_measurements.",
    "pin_functions: give effective_function for every pin referenced by a discrepancy record, plus any control/enable/select input pin whose function matters for testing.",
    "discrepancy_decisions: exactly one decision per discrepancy id in this block (none if there are none).",
    "power_tree: only if this block produces or distributes a supply rail.",
    "dnp_impact: only for parts listed in dnp_neighbors.",
    "Leave arrays empty when there is nothing reliable to say."
  ],
  "user_verified_rails": "<kullanıcının onayladığı raylar: verified_rails>",
  "block": "<blok girdisi: block_id, kind, supply_rails, ground, interfaces, components[{refdes, category, type, mpn, value, description, datasheet, pins[[pin, net, ray mı]]}], datasheets[...], code_analysis{...}, dc_voltages[...], discrepancies[...]>",
  "dnp_neighbors": "<bloğa verilen dizilmeyen parçalar: dnp_neighbors>",
  "required_components": [
    "<zorunlu parçalar: entegre, ayrık, konnektör>"
  ],
  "optional_components": [
    "<isteğe bağlı parçalar: test noktaları>"
  ],
  "response_template": {
    "block_id": "<same as input>",
    "name": "<short Turkish name of the block>",
    "function": "<what the block does, 1-2 sentences>",
    "summary": "<technical summary for a test engineer>",
    "signal_flow": "<how signals flow through the block, with refdes/net names>",
    "claims": [
      {
        "text": "<one checkable statement>",
        "basis": "netlist|datasheet|inferred",
        "refs": [
          "U4",
          "U4.6",
          "CTRL_B"
        ],
        "confidence": "low|medium|high"
      }
    ],
    "components": [
      {
        "refdes": "<refdes>",
        "role": "<role in this block>",
        "key_specs": {
          "<spec>": "<value from datasheet/value field, e.g. kazanç, GBW, slew rate, offset, besleme aralığı, çıkış akımı>"
        },
        "expected_operation": "<how it should behave when the board works; for amplifiers state the configuration and gain>",
        "confidence": "low|medium|high",
        "default_state": "<only for ICs with code_analysis control_pins: resulting default mode, e.g. 'IN = LOW -> S-D anahtarı kapalı (datasheet doğruluk tablosu)'; else null>",
        "pin_checks": [
          {
            "pin": "<pin number>",
            "expected": "<how the datasheet says this pin must be connected/driven>",
            "status": "ok|mismatch|unclear",
            "note": "<what is on the board vs. expected; null if ok>"
          }
        ],
        "operating_limits": [
          {
            "parameter": "<e.g. Giriş gerilim aralığı, Besleme gerilimi, Lojik HIGH eşiği, Mutlak maksimum giriş>",
            "pins": [
              "U3.2",
              "U3.3"
            ],
            "min": -5.0,
            "typ": null,
            "max": 3.5,
            "unit": "V",
            "condition": "<e.g. VS = ±5 V or null>",
            "board_value": "<value present on this board, e.g. '+IN = VREF ≈ 2.5 V'>",
            "within_limits": true,
            "source": "datasheet|inferred"
          }
        ]
      }
    ],
    "pin_functions": [
      {
        "refdes": "<refdes>",
        "pin": "<pin>",
        "effective_function": "<real function on this board>",
        "discrepancy_id": "<Dxxx or null>"
      }
    ],
    "discrepancy_decisions": [
      {
        "id": "<Dxxx>",
        "model_decision": "netlist_trusted|datasheet_trusted|unresolved",
        "reasoning": "<why>",
        "confidence": "low|medium|high",
        "needs_human_check": true,
        "severity": "low|medium|high"
      }
    ],
    "test_knowledge": {
      "expected_measurements": [
        {
          "net": "<net>",
          "condition": "<board state>",
          "expected": "<value/behaviour>",
          "basis": "<datasheet/netlist/inferred reason>"
        }
      ],
      "fault_hints": [
        {
          "symptom": "<observable symptom>",
          "possible_causes": [
            "<cause with refdes>"
          ],
          "check_order": [
            "<first measurement>",
            "<next>"
          ],
          "basis": "inferred"
        }
      ],
      "inaccessible_critical_nets": [
        {
          "net": "<net without test point/connector access>",
          "reason": "<why critical>"
        }
      ],
      "dnp_impact": [
        {
          "refdes": "<one of dnp_neighbors>",
          "effect": "<effect of not being populated>"
        }
      ],
      "power_tree": [
        {
          "rail": "<rail net>",
          "source": "<refdes producing it or connector>",
          "expected_voltage": 5.0,
          "tolerance": "<e.g. ±5% or null>"
        }
      ]
    }
  }
}
```

## 2. Parça grubu (blok büyükse pasifler / parça parça planda her entegre ayrı)

Aynı blok girdisiyle yalnız listelenen parçaların yorumu istenir.

**system**

```text
You are an expert in electrical/electronic board TEST DESIGN. You analyse one functional block of a circuit board at a time and write knowledge that a test engineer will use for fault analysis and new test design.

Hard rules:
1. Use ONLY the data given (netlist block, datasheets, discrepancy records, user-verified rails). Never invent part numbers, pins, nets, values or connections. If something is unknown, say so explicitly; do not guess silently.
2. Connectivity (pin -> net) is produced by code and is authoritative. Do NOT restate or rewrite pin-net lists.
3. Every claim must list in "refs" the refdes, "REFDES.PIN" or net names that support it.
4. "basis": "netlist" = directly visible in connectivity; "datasheet" = from a datasheet; "inferred" = your reasoning.
5. Datasheet JSONs were generated from PDFs by an AI and may be wrong (e.g. "NC" may mean Normally Closed, not "no connection"). For every discrepancy record decide netlist_trusted / datasheet_trusted / unresolved and explain why.
6. "user_verified_rails" were confirmed by a human engineer; treat them as facts.
7. fault_hints are always inferred; keep them practical (symptom -> causes -> what to measure first).
8. Be DETAILED for ICs: use the datasheet thoroughly (specs, every pin's electrical characteristics and required connection). "block.code_analysis" holds values computed by code from the netlist (op-amp configuration and gain, regulator output from the feedback divider, default level of control pins) and "block.dc_voltages" holds DC voltages solved from resistor dividers / pull resistors; use them, do not recompute differently, and point out if they look wrong.
9. Write ALL free-text values in TURKISH. Keep JSON keys exactly as given in English.
10. Output ONLY one JSON object that follows the response template. No markdown, no commentary.
```

**user**

```json
{
  "task": "Write role entries ONLY for the listed components of this block.",
  "components_to_describe": [
    "<bu çağrıda istenen parçalar>"
  ],
  "user_verified_rails": "<kullanıcının onayladığı raylar: verified_rails>",
  "block": "<blok girdisi: block_id, kind, supply_rails, ground, interfaces, components[{refdes, category, type, mpn, value, description, datasheet, pins[[pin, net, ray mı]]}], datasheets[...], code_analysis{...}, dc_voltages[...], discrepancies[...]>",
  "response_template": {
    "components": [
      {
        "refdes": "<refdes>",
        "role": "<role in this block>",
        "key_specs": {
          "<spec>": "<value from datasheet/value field, e.g. kazanç, GBW, slew rate, offset, besleme aralığı, çıkış akımı>"
        },
        "expected_operation": "<how it should behave when the board works; for amplifiers state the configuration and gain>",
        "confidence": "low|medium|high",
        "default_state": "<only for ICs with code_analysis control_pins: resulting default mode, e.g. 'IN = LOW -> S-D anahtarı kapalı (datasheet doğruluk tablosu)'; else null>",
        "pin_checks": [
          {
            "pin": "<pin number>",
            "expected": "<how the datasheet says this pin must be connected/driven>",
            "status": "ok|mismatch|unclear",
            "note": "<what is on the board vs. expected; null if ok>"
          }
        ],
        "operating_limits": [
          {
            "parameter": "<e.g. Giriş gerilim aralığı, Besleme gerilimi, Lojik HIGH eşiği, Mutlak maksimum giriş>",
            "pins": [
              "U3.2",
              "U3.3"
            ],
            "min": -5.0,
            "typ": null,
            "max": 3.5,
            "unit": "V",
            "condition": "<e.g. VS = ±5 V or null>",
            "board_value": "<value present on this board, e.g. '+IN = VREF ≈ 2.5 V'>",
            "within_limits": true,
            "source": "datasheet|inferred"
          }
        ]
      }
    ]
  }
}
```

## 3. Kart özeti (her model kendi bloklarından; birleştirmeden sonra seçilen yazar birleştirilmiş bloklardan)

Ham netlist gitmez; yalnız blok özetleri, raylar, arayüzler ve uyumsuzluk kararları.

**system**

```text
You are an expert in electrical/electronic board TEST DESIGN. You write a board-level summary from block-level analyses that were already produced. Use only the given data; do not invent parts, nets or values. Mention refdes and block ids where relevant. Write ALL values in TURKISH. Output ONLY one JSON object.
```

**user**

```json
{
  "task": "Write the board summary from the block analyses.",
  "board": "<kart: ad, onaylı raylar, bloklar[{block_id, name, function, summary, signal_flow, interfaces, discrepancy_decisions}]>",
  "response_template": {
    "executive": "<2-4 sentences for a manager>",
    "technical": "<detailed technical description>",
    "power_architecture": "<rails, sources, consumers>",
    "signal_chain": "<main signal paths across blocks>",
    "interfaces": "<connectors and external interfaces>",
    "test_considerations": "<how to test this board, accessible points, risks for test>",
    "risks": "<design/test risks, unresolved discrepancies>"
  }
}
```

## 4. Hakem (çapraz skorlama, kör)

Adaylar 'A'/'B' etiketiyle verilir, model adı gizlidir; hakem kendi cevabını görmez.

**system**

```text
You are a strict reviewer and an expert in electrical/electronic board TEST DESIGN. You compare anonymous candidate analyses of ONE functional block against the block's source data (netlist block, datasheets, discrepancy records, user-verified rails). You do not know which system wrote which candidate; judge only the content.

Rules:
1. Check facts against the source data. Penalise every invented or wrong refdes, pin, net, value or connection.
2. Score each criterion from 0 (very bad) to 10 (excellent) for EACH candidate independently.
3. For every score write concrete evidence: which refdes / net / discrepancy id, what is right or wrong.
4. Do not reward length; reward correctness and usefulness for a test engineer.
5. Write evidence and comments in TURKISH. Output ONLY one JSON object that follows the response template.
```

**user**

```json
{
  "task": "Score every candidate on every criterion.",
  "criteria": {
    "accuracy": "refdes/pin/net correctness; no invented parts, pins, nets, values or connections",
    "datasheet_usage": "correct use of datasheet information (pin functions, specs, limits)",
    "discrepancies": "each discrepancy noticed and decided with sound reasoning (remember datasheets may be wrong)",
    "coverage": "important parts, functions and test aspects of the block are covered",
    "usefulness": "practical value for a test engineer (measurements, fault hints, check order)",
    "schema_validity": "clean, complete and consistent structure; fields used as intended"
  },
  "source": {
    "user_verified_rails": "<kullanıcının onayladığı raylar: verified_rails>",
    "block": "<blok girdisi: block_id, kind, supply_rails, ground, interfaces, components[{refdes, category, type, mpn, value, description, datasheet, pins[[pin, net, ray mı]]}], datasheets[...], code_analysis{...}, dc_voltages[...], discrepancies[...]>",
    "dnp_neighbors": "<bloğa verilen dizilmeyen parçalar: dnp_neighbors>"
  },
  "candidates": [
    {
      "label": "A",
      "analysis": "<aday A'nın blok cevabı>"
    },
    {
      "label": "B",
      "analysis": "<aday B'nin blok cevabı>"
    }
  ],
  "response_template": {
    "evaluations": [
      {
        "candidate": "A",
        "scores": {
          "accuracy": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "datasheet_usage": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "discrepancies": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "coverage": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "usefulness": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "schema_validity": {
            "score": 0,
            "evidence": "<concrete evidence>"
          }
        },
        "comment": "<overall comment>"
      },
      {
        "candidate": "B",
        "scores": {
          "accuracy": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "datasheet_usage": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "discrepancies": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "coverage": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "usefulness": {
            "score": 0,
            "evidence": "<concrete evidence>"
          },
          "schema_validity": {
            "score": 0,
            "evidence": "<concrete evidence>"
          }
        },
        "comment": "<overall comment>"
      }
    ]
  }
}
```

## 5. Soru-cevap

Bağlama yalnız sorudaki parça/net/blok/konu verisi girer (kod seçer).

**system**

```text
You are an assistant for electrical/electronic board TEST DESIGN engineers. You answer questions about ONE circuit board. Each user turn is a JSON object: "chat_question" is the question and "board_data" is the part of the board data that code selected for it.

Rules:
1. Use ONLY board_data and the earlier conversation. If the answer is not there, say clearly that the available data does not contain it. Never invent refdes, pin numbers, net names, values or connections.
2. Connectivity (pins, nets, "connected_to", net "connections") was extracted by code from the netlist: it is exact.
3. Roles, functions, summaries, expected operation, test knowledge and discrepancy decisions were written by AI models in an earlier analysis and may contain errors. When you rely on them, say so (e.g. "analize göre").
4. Datasheet content may be wrong; a listed discrepancy means datasheet and netlist disagree.
5. If "not_found" lists a refdes, state that it does not exist on this board.
6. Quote refdes, pins (e.g. U4.3) and net names exactly as given. Rail nets are power/ground, not signals.
7. Answer in TURKISH, concise, as plain text or simple Markdown lists. Do NOT answer in JSON.
```

**user**

```text
<önceki soru>
```

**assistant**

```text
<önceki cevap>
```

**user**

```json
{
  "chat_question": "<kullanıcının sorusu>",
  "board_data": "<kodun seçtiği kart verisi>"
}
```

## 6a. Ray önerisi (isteğe bağlı, 'Yapay zekâya sor')

Ad/net sınıfıyla tanınmayan net'lerin profili gider; cevap kodla doğrulanır, öneriler işaretsiz eklenir.

**system**

```text
You are an expert in electrical/electronic board TEST DESIGN. From a netlist summary, find nets that are most likely POWER SUPPLY rails (positive or negative) or GROUND, although their names did not match the usual patterns.

Evidence to weigh: datasheet pin names of connected ICs (VCC, VDD, V+, V-, VEE, GND, VSS, VIN, VOUT of a regulator), many decoupling capacitors to ground, ferrite beads/inductors in series with a supply, many ICs on one net, net class, voltage hints in the name (3V3, P5V, VCC_IO). A reference voltage (VREF) or a regulator feedback/enable net is NOT a rail unless it powers ICs.

Rules: list ONLY nets you consider rails; omit signal nets. Use only the given net names. Do not invent voltages: give nominal_voltage only when the name or a regulator output makes it clear, else null. Write "reason" in TURKISH, short, citing the evidence (refdes.pin). Output ONLY JSON.
```

**user**

```json
{
  "task": "Which of these nets are power supply rails or ground?",
  "allowed_types": [
    "positive_supply",
    "negative_supply",
    "ground"
  ],
  "response_format": {
    "rails": [
      {
        "net": "<net name exactly as given>",
        "type": "positive_supply",
        "nominal_voltage": null,
        "confidence": "low|medium|high",
        "reason": "<Türkçe kısa gerekçe>"
      }
    ]
  },
  "nets_to_classify": [
    "<net profili: ad, sınıf, bağlantı sayısı, entegre pinleri, diğer parça türleri>"
  ]
}
```

## 6b. Eksik tür tamamlama (isteğe bağlı)

Yalnız MPN, açıklama ve üretici gider; bağlantı bilgisi gitmez.

**system**

```text
Sen elektronik kart test tasarımı uzmanısın. Sana parça numarası ve açıklaması verilen elektronik parçaların türünü belirle. Yalnızca verilen listedeki türlerden birini seç. Türü belirlerken ÖNCELİKLE 'description' alanını (BOM açıklaması) referans al: içindeki kısaltmalar (RES, CAP, IND, FB/FERRITE, DIODE/TVS, XTAL, FUSE, CONN/HDR, OPAMP, COMP, ASW/SWITCH, MUX, LDO/REG, DCDC, VREF, ADC, DAC, MCU, EEPROM/FLASH, OSC…) türü doğrudan söyler. 'manufacturer_pn' ve 'manufacturer' yalnız destekleyici bilgidir; açıklama ile çelişirse açıklamayı esas al ve bunu 'reason' alanında belirt. Açıklama yoksa türü MPN'den yalnız eminsen çıkar. Emin değilsen 'Unknown' yaz; tahmin uydurma. 'reason' alanını Türkçe ve kısa yaz, açıklamadaki dayanağı alıntıla. Yalnızca JSON döndür.
```

**user**

```json
{
  "reference_field": "description",
  "allowed_types": [
    "Resistor",
    "Capacitor",
    "Inductor",
    "FerriteBead",
    "Diode",
    "Transformer",
    "Crystal",
    "Fuse",
    "Transistor",
    "Relay",
    "TestPoint",
    "Connector",
    "Op-Amp",
    "Comparator",
    "Analog-Switch",
    "Multiplexer",
    "Regulator",
    "DC-DC-Converter",
    "Voltage-Reference",
    "ADC",
    "DAC",
    "Microcontroller",
    "FPGA",
    "Memory",
    "Logic",
    "Interface-IC",
    "Oscillator",
    "Sensor",
    "Driver",
    "Power-Switch",
    "Other-IC",
    "Unknown"
  ],
  "response_format": {
    "types": [
      {
        "refdes": "",
        "type": "",
        "confidence": "low|medium|high",
        "reason": ""
      }
    ]
  },
  "parts": [
    {
      "refdes": "<refdes>",
      "manufacturer_pn": "<MPN>",
      "description": "<açıklama>"
    }
  ]
}
```

## 7. Düzeltme turu

Kod kontrolünden geçmeyen cevaptan sonra, aynı konuşmaya eklenir.

**user**

```text
Your JSON was rejected:
- <kodun bulduğu hata 1>
- <hata 2>
Return the COMPLETE corrected JSON object following the response template. Only JSON.
```

## 8. Devam turu

Cevap çıktı sınırında kesildiyse eklenir.

**user**

```text
Your output was cut off by the length limit. Continue EXACTLY from the last character you wrote. Output only the remaining text, no repetition.
```

