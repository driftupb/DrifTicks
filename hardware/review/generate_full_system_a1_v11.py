"""Rebuild REV1 11.0 in a staging directory. Never overwrite the source during generation.
Requires PyMuPDF for rendered text checks.
Usage: python -B generate_full_system_a1_v11.py STAGE
Review the exported netlist, ERC, BOM and PDF before copying the candidate schematic.
"""
import re, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
SCRATCH = Path(sys.argv[1]).resolve()
source = ROOT / "hardware/DriftTicks-REV1/DrifTicks-REV1.kicad_sch"
if SCRATCH == source.parent:
    raise SystemExit("Use a separate staging directory")
SCRATCH.mkdir(exist_ok=True, parents=True)
for table in ("sym-lib-table","fp-lib-table"):
    content = (source.parent/table).read_text().replace("${KIPRJMOD}/../libraries", (ROOT/"hardware/libraries").as_posix())
    (SCRATCH/table).write_text(content)
shutil.copyfile(source.with_suffix(".kicad_pro"), SCRATCH / "DrifTicks-REV1.kicad_pro")

PROJ_SYM = ROOT / "hardware/libraries/kicad/DrifTicks.kicad_sym"
PROJ_FP = ROOT / "hardware/libraries/kicad/DrifTicks.pretty"
OUT_SCH = SCRATCH / source.name
KICAD_CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"

sys.path.insert(0, str(ROOT / "tools/kicad"))
from compact_sch import CompactSchBuilder, audit_schematic, clear_lib_cache

clear_lib_cache()

sch = CompactSchBuilder(
    project_name="DrifTicks-REV1",
    root_uuid="246c5cb8-552c-44f7-9135-6f0d8e8e0f01",
    paper="A1",
    title="DrifTicks REV1 — GNSS-Disciplined 10 MHz Timebase",
    date="2026-12-24",
    rev="11.0",
    company="DRIFT / DrifTicks",
    comments=[
        "5V inputs: LM66100 OR + shared TPS259630 | C9: 4u7 bulk",
        "STM32C593 + LAN8742A + MAX-M10M + CDCE913 + 4x BNC",
        "Passives >= 0603 | 2u2 decoupling | Real DNP on R54-56",
    ],
)

for lib, sym in [
    ("Device", "R"), ("Device", "C"), ("Device", "C_Polarized"), ("Device", "L"),
    ("Power_Management", "TPS2596xx"), ("Device", "D_Zener"), ("Device", "D_Schottky"), ("Device", "D_TVS_Dual_AAC"), ("Device", "FerriteBead_Small"), ("Device", "LED"),
    ("Comparator", "TLV7031DBV"), ("74xGxx", "74LVC2G07"), ("74xGxx", "74LVC1G34"), ("74xGxx", "74LVC2G34"),
    ("Power_Management", "MIC2091-1YM5"), ("Power_Management", "LM66100DCK"),
    ("Interface", "PCA9306"), ("Sensor_Humidity", "SHT4x"),
    ("Power_Protection", "USBLC6-2SC6"), ("Power_Protection", "NUP2105L"),
    ("Connector", "Conn_Coaxial"), ("Connector", "TestPoint"), ("Connector", "USB_C_Receptacle_USB2.0_16P"),
    ("Connector_Generic", "Conn_01x04"),
    ("Jumper", "Jumper_2_Open"), ("Mechanical", "MountingHole_Pad"),
    ("power", "+5V"), ("power", "+3V3"), ("power", "+1V8"), ("power", "GND"), ("power", "PWR_FLAG"),
]:
    sch.register(lib, sym)

for sym in [
    "MAX-M10M-20B", "LDL212DR", "STDC14", "73100-0105",
    "XLH53V010.000000I", "DAC60501MDGSR", "CDCE913PWR", "STM32C593RET6", "TCAN1472VDDFRQ1",
    "LAN8742A-CZ-TR", "ARJM11D7-009-AB-EW2",
]:
    sch.register("DrifTicks", sym, PROJ_SYM)

# ===========================================================================
# VERIFIED IN-STOCK COMPONENT METADATA
# ===========================================================================
CAP_2U2 = dict(
    footprint="Capacitor_SMD:C_0603_1608Metric", mpn="GRM188R6YA225KA12D",
    datasheet="https://www.mouser.com/datasheet/3/76/1/GRM188R6YA225KA12-04A.pdf",
    desc="2.2uF 35V X5R 10% 0603 Murata decoupling capacitor",
)
CAP_10N = dict(
    footprint="Capacitor_SMD:C_0603_1608Metric", mpn="GCM188R71H103KA37J",
    datasheet="https://search.murata.co.jp/Ceramy/image/img/A01X/G101/ENG/GCM188R71H103KA37-01.pdf",
    desc="10nF 50V X7R 10% 0603 Murata AEC-Q200 bypass capacitor",
)
CAP_470P = dict(
    footprint="Capacitor_SMD:C_0603_1608Metric", mpn="C0603C471J5GACTU",
    datasheet="https://www.mouser.com/datasheet/3/72/1/KEM_C1003_C0G_SMD.pdf",
    desc="470pF 50V C0G 5% 0603 KEMET LAN8742A VDDCR high-freq bypass capacitor",
)
CAP_47P = dict(
    footprint="Capacitor_SMD:C_0603_1608Metric", mpn="CL10C470JB8NNNC",
    datasheet="https://product.samsungsem.com/mlcc/CL10C470JB8NNN.do",
    desc="47pF 50V C0G 5% 0603 Samsung RF DC block capacitor",
)
CAP_47U = dict(
    footprint="Capacitor_SMD:CP_Elec_5x5.4", mpn="EEE-1CA470WAR",
    datasheet="https://industrial.panasonic.com/cdbs/www-data/pdf/RDE0000/ABA0000C1216.pdf",
    desc="47uF 16V SMD aluminum electrolytic bulk input capacitor (IMU convention)",
)
def res_meta(mpn, desc, fp="Resistor_SMD:R_0603_1608Metric", ds="https://www.mouser.com/catalog/specsheets/YAGEO_PYu_RC_Group_51_RoHS_L_12.pdf"):
    return dict(footprint=fp, mpn=mpn, datasheet=ds, desc=desc)

R_10R   = res_meta("RCL121810R0FKEK", "10 Ohm 1% 1W Vishay wide terminal shunt", "Resistor_SMD:R_1218_3246Metric", "https://www.vishay.com/docs/20046/rcle3.pdf")
R_560R  = res_meta("RC0603FR-07560RL", "560 Ohm 1% 0.1W 0603 YAGEO resistor")
R_100K  = res_meta("RC0603FR-07100KL", "100k 1% 0.1W 0603 YAGEO resistor")
R_1M    = res_meta("RC0603FR-071ML",   "1M 1% 0.1W 0603 YAGEO USB-C shield-to-GND bleed resistor")
R_18K   = res_meta("AF0603FR-0718KL",  "18k 1% 0.1W 0603 YAGEO anti-sulfur resistor", ds="https://www.mouser.com/datasheet/3/508/1/PYu-AF_51_RoHS_L_9.pdf")
R_10K   = res_meta("RC0603FR-0710KL",  "10k 1% 0.1W 0603 YAGEO resistor")
R_5K23  = res_meta("RC0603FR-075K23L", "5.23k 1% 0.1W 0603 YAGEO resistor")
R_5K1   = res_meta("RC0603FR-075K1L",  "5.1k 1% 0.1W 0603 YAGEO USB-C CC pull-down resistor")
R_4K7   = res_meta("RC0603FR-074K7L",  "4.7k 1% 0.1W 0603 YAGEO I2C pull-up resistor")
R_200K  = res_meta("RC0603FR-07200KL", "200k 1% 0.1W 0603 YAGEO PCA9306 VREF2 bias resistor")
R_1K    = res_meta("RC0603FR-071KL",   "1k 1% 0.1W 0603 YAGEO resistor")
R_12K1  = res_meta("RC0603FR-0712K1L", "12.1k 1% 0.1W 0603 YAGEO LAN8742A RBIAS resistor")
R_1K5   = res_meta("RC0603FR-071K5L",  "1.5k 1% 0.1W 0603 YAGEO MDIO pull-up resistor")
R_470R  = res_meta("RC0603FR-07470RL", "470 Ohm 1% 0.1W 0603 YAGEO Ethernet MagJack LED resistor")
R_49R9  = res_meta("RC0603FR-0749R9L", "49.9 Ohm 1% 0.1W 0603 YAGEO Ethernet MDI termination resistor")
R_330R  = res_meta("RC0603FR-07330RL", "330 Ohm 1% 0.1W 0603 YAGEO status LED current-limit resistor")
R_120R  = res_meta("RC0603FR-07120RL", "120 Ohm 1% 0.1W 0603 YAGEO CAN-FD termination resistor")
R_100R  = res_meta("RC0603FR-07100RL", "100 Ohm 1% 0.1W 0603 YAGEO 1V8 LED current-limit resistor")
R_39R   = res_meta("RC0603FR-0739RL",  "39 Ohm 1% 0.1W 0603 YAGEO 50-Ohm source termination")
R_33R   = res_meta("RC0603FR-0733RL",  "33 Ohm 1% 0.1W 0603 YAGEO clock series damping resistor")
R_0R    = res_meta("RC0603JR-070RL",   "0 Ohm 0603 YAGEO jumper / current-shunt link")

FB_META = dict(
    footprint="Inductor_SMD:L_0603_1608Metric", mpn="BLM18HE152SN1D",
    datasheet="https://www.mouser.com/datasheet/3/76/2/ENFA0004.pdf",
    desc="1500 Ohm @ 100MHz / 1800 Ohm @ 1GHz 500mA 0603 RF ferrite bead",
)
BUF_META = dict(
    footprint="Package_TO_SOT_SMD:SOT-23-5", mpn="SN74LVC1G34DBVR",
    datasheet="https://www.ti.com/lit/ds/symlink/sn74lvc1g34.pdf",
    desc="Single non-inverting LVCMOS buffer, 1.65-5.5V, 5V-tolerant input, 24mA, SOT-23-5",
)
LDO_META = dict(
    footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", mpn="LDL212DR",
    datasheet="https://www.st.com/resource/en/datasheet/ldl212.pdf",
    desc="1.2A low-dropout adjustable linear regulator, Vadj=1.18V, SOIC-8 (IMU reuse)",
)
IDEAL_DIODE_META = dict(
    footprint="Package_TO_SOT_SMD:SOT-363_SC-70-6", mpn="LM66100DCKR",
    datasheet="https://www.ti.com/lit/ds/symlink/lm66100.pdf",
    desc="TI 1.5A ideal diode with reverse-current blocking for 5V USB/CAN OR-ing, SC-70-6",
)
BNC_META = dict(
    footprint="DrifTicks:73100-0105", mpn="73100-0105",
    datasheet="https://www.molex.com/en-us/products/part-detail/731000105",
    desc="Molex 50 Ohm right-angle PCB mount BNC jack",
)
TP_META = dict(
    footprint="TestPoint:TestPoint_Pad_D2.0mm", mpn="TP_PAD_2MM",
    datasheet="https://www.kicad.org/",
    desc="2.0mm circular exposed copper probe test point pad",
)
MH_META = dict(
    footprint="MountingHole:MountingHole_3.2mm_M3_DIN965_Pad", mpn="M3_MOUNTING_HOLE",
    datasheet="https://www.kicad.org/",
    desc="M3 (3.2mm drill) plated mounting hole with ground pad",
)
JST_XH_META = dict(
    footprint="Connector_JST:JST_XH_S4B-XH-A_1x04_P2.50mm_Horizontal", mpn="S4B-XH-A(LF)(SN)",
    datasheet="https://www.mouser.com/datasheet/3/1070/1/eXH.pdf",
    desc="JST XH 1x4 2.50mm right-angle shrouded CAN header (IMU reuse)",
)

sig_tp_counter = 0
def add_tp(val, x, y, rot=0, ref_off=None, val_off=None):
    global sig_tp_counter
    sig_tp_counter += 1
    ref = f"TP{sig_tp_counter}"
    if ref_off is None:
        ref_off = (0, -5.08, "") if rot == 0 else (0, 5.08, "")
    if val_off is None:
        val_off = (0, -6.985, "") if rot == 0 else (0, 6.985, "")
    return sch.place("Connector:TestPoint", ref, val, x, y, rot=rot, ref_offset=ref_off, val_offset=val_off, **TP_META)


# ===========================================================================

# ===========================================================================
# BLOCK 1 (TOP STRIP): DUAL IDEAL-DIODE 5V POWER OR-ING + CASCADED LDOs (+5V -> +3V3 -> +1V8)
# ===========================================================================
sch.heading("1. POWER INPUTS - 5V ONLY | CURRENT LIMIT, OVLO, REVERSE BLOCKING AND CASCADED LDOs", 25.40, 20.32, (180, 0, 40))

P5_Y = 38.10
P5_CAN_Y = 68.58

CAP_4U7 = dict(
    footprint="Capacitor_SMD:C_0805_2012Metric", mpn="CL21A475KAQNNNE",
    datasheet="https://product.samsungsem.com/mlcc/CL21A475KAQNNN.do",
    desc="4.7uF 25V X5R 10% 0805 Samsung MLCC downstream bulk after input selection",
)
CAP_100N = dict(
    footprint="Capacitor_SMD:C_0603_1608Metric", mpn="C0603C104K5RAC7867",
    datasheet="https://content.kemet.com/datasheets/KEM_C1002_X7R_SMD.pdf",
    desc="100nF 50V X7R 10% 0603 KEMET MLCC (datasheet-mandated RC/reset filter)",
)
ESD7L_META = dict(
    footprint="Package_TO_SOT_SMD:SOT-723", mpn="ESD7L5.0DT5G",
    datasheet="https://www.onsemi.com/pdf/datasheet/esd7l5.0d-d.pdf",
    desc="0.25pF/0.5pF 5V ultra-low-cap silicon ESD TVS diode, SOT-723",
)
# Regulated 5 V sources only. The shared limiter cannot protect the LM66100 inputs.
def shunt(x, sym, ref, val, meta, line_y, rot=0):
    p = sch.place_by_pin(sym, ref, val, "1", (x,round(line_y+2.54,4)),
        rot=rot, ref_offset=(2.54,-1.27,"left"), val_offset=(2.54,1.27,"left"), **meta)
    sch.wire(x,line_y,*p["1"])
    sch.junction(x,line_y)
    sch.gnd_on_pin(p["2"])

def feed(usb, destination):
    y = destination[1]
    raw = (40.64,y)
    cap = 40 if usb else 43
    sch.wire(*raw,*destination)
    sch.label("VBUS_USB" if usb else "VBUS_CAN",*raw)
    sch.pwr_flag(53.34,y)
    sch.junction(53.34,y)
    # K pad 1 to positive line; band faces pin 1 on D_SMA.
    shunt(58.42,"Device:D_Zener","D16" if usb else "D10","SMAJ6.0A",
        dict(footprint="Diode_SMD:D_SMA",mpn="SMAJ6.0A",
             datasheet="https://www.littelfuse.com/assetdocs/littelfuse_tvs_diode_smaj_datasheet?assetguid=13c2a823-03b8-4d1f-9ddc-9b44670aed9d",
             desc="Littelfuse 6V unidirectional TVS, 400W pulse, SMA"),y,rot=270)
    shunt(76.20,"Device:C",f"C{cap}","2u2",CAP_2U2,y)
    return raw

def shared_limit(start):
    y,base,cap = start[1],68,40
    ef = sch.place_by_pin("Power_Management:TPS2596xx", "U22", "TPS259630DDAT",
        "4", (193.04, y), ref_offset=(0,-13.335,""), val_offset=(0,-11.43,""),
        mpn="TPS259630DDAT", footprint="Package_SO:TI_SO-PowerPAD-8",
        datasheet="https://www.ti.com/lit/ds/symlink/tps2596.pdf",
        desc="2.7-19V eFuse, adjustable OVLO and current limit, thermal latch-off, DDA")
    sch.wire(*start,*ef["4"])
    sch.label("OR_5V",149.86,y)
    sch.pwr_flag(143.51,y)
    sch.junction(143.51,y)
    sch.gnd_on_pin(ef["1"])
    shunt(157.48,"Device:C","C42","2u2",CAP_2U2,y)
    # TI section 9.2.3. 1.2 V rising thresholds: 4.26 V UVLO, 5.50 V OVLO.
    pos=(167.64,round(y+1.27,4))
    sch.wire(167.64,y,*pos)
    sch.junction(167.64,y)
    for j,(value,code) in enumerate([("27k","27K"),("2.4k","2K4"),("8.2k","8K2")]):
        mpn="RC0603FR-07"+code+"L"
        resistor=sch.place_by_pin("Device:R",f"R{base+j}",value,"1",pos,
            **res_meta(mpn,value+" 1% 0603 eFuse threshold divider",
            ds="https://www.yageogroup.com/component-documentation/download/specsheet/"+mpn))
        pos=resistor["2"]
        if j<2:
            pin=ef[("3","8")[j]]
            elbow=(177.8,184.15)[j]
            sch.poly([pos,(elbow,pos[1]),(elbow,pin[1]),pin])
            sch.junction(*pos)
    sch.gnd_on_pin(pos)
    dv = sch.place_by_pin("Device:C",f"C{cap+1}","10n","1",(189.23,ef["2"][1]),
        ref_offset=(-2.54,-1.27,"right"),val_offset=(-2.54,1.27,"right"),**CAP_10N)
    sch.wire(*dv["1"],*ef["2"])
    sch.gnd_on_pin(dv["2"])
    ilm = sch.place_by_pin("Device:R",f"R{base+3}","909R","1",(218.44,ef["7"][1]),
        **res_meta("ERJ-3EKF9090V","909 ohm 1% 0603 current limit",
          ds="https://industrial.panasonic.com/ww/products/pt/general-purpose-chip-resistors/models/ERJ3EKF9090V"))
    sch.wire(*ef["7"],*ilm["1"])
    sch.gnd_on_pin(ilm["2"])
    pull = sch.place_by_pin("Device:R",f"R{base+4}","10k","1",(220.98,ef["6"][1]),
        rot=90, ref_offset=(0,-2.54,""),val_offset=(0,2.54,""),**R_10K)
    sch.wire(*ef["6"],*pull["1"])
    sch.wire(*pull["2"],233.68,pull["2"][1])
    sch.power("+3V3",233.68,pull["2"][1])
    sch.wire(*ef["5"],317.50,y)
    shunt(241.30,"Device:D_Schottky","D17","B120-E3",
        dict(mpn="B120-E3/61T",footprint="Diode_SMD:D_SMA",desc="20V 1A negative transient clamp",
             datasheet="https://www.vishay.com/docs/88946/b120.pdf"),y,rot=270)

# U17: LM66100DCKR Ideal Diode #1 — CE (pin 3) tied to VOUT (pin 6) for TI Always-ON Reverse-Current-Blocking OR-ing!
u17 = sch.place_by_pin("Power_Management:LM66100DCK", "U17", "LM66100DCKR", "1", (99.06, P5_Y), ref_offset=(0, -6.985, ""), val_offset=(0, -8.89, ""), **IDEAL_DIODE_META)
sch.gnd_on_pin(u17["2"], drop=0.0)
sch.no_connect(*u17["5"])
usb_feed = feed(True, u17["1"])
r35 = sch.place_by_pin("Device:R", "R35", "0R", "1", (round(u17["6"][0] + 7.62, 4), P5_Y), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_0R)
sch.wire(u17["6"][0], P5_Y, r35["1"][0], P5_Y)
sch.label("OR_USB", round(u17["6"][0] + 0.635, 4), P5_Y, justify="left bottom")
# CE (pin 3) -> VOUT (pin 6 / OR_USB) cleanly below U17!
sch.poly([u17["3"], (round(u17["3"][0] - 2.54, 4), u17["3"][1]), (round(u17["3"][0] - 2.54, 4), round(P5_Y + 15.24, 4)), (round(u17["6"][0] + 2.54, 4), round(P5_Y + 15.24, 4)), (round(u17["6"][0] + 2.54, 4), P5_Y)])
sch.junction(round(u17["6"][0] + 2.54, 4), P5_Y)

# U18: LM66100DCKR Ideal Diode #2 — CE (pin 3) tied to VOUT (pin 6) for continuous dual-5V OR-ing!
u18 = sch.place_by_pin("Power_Management:LM66100DCK", "U18", "LM66100DCKR", "1", (99.06, P5_CAN_Y), ref_offset=(0, -6.985, ""), val_offset=(0, -8.89, ""), **IDEAL_DIODE_META)
feed(False, u18["1"])
sch.gnd_on_pin(u18["2"], drop=0.0)
sch.no_connect(*u18["5"])
r36 = sch.place_by_pin("Device:R", "R36", "0R", "1", (round(u18["6"][0] + 7.62, 4), P5_CAN_Y), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_0R)
sch.wire(u18["6"][0], P5_CAN_Y, r36["1"][0], P5_CAN_Y)
sch.label("OR_CAN", round(u18["6"][0] + 0.635, 4), P5_CAN_Y, justify="left bottom")
# CE (pin 3) -> VOUT (pin 6 / OR_CAN) cleanly below U18!
sch.poly([u18["3"], (round(u18["3"][0] - 2.54, 4), u18["3"][1]), (round(u18["3"][0] - 2.54, 4), round(P5_CAN_Y + 15.24, 4)), (round(u18["6"][0] + 2.54, 4), round(P5_CAN_Y + 15.24, 4)), (round(u18["6"][0] + 2.54, 4), P5_CAN_Y)])
sch.junction(round(u18["6"][0] + 2.54, 4), P5_CAN_Y)

sch.poly([r36["2"], (139.70,P5_CAN_Y), (139.70,P5_Y)])
sch.wire(*r35["2"],139.70,P5_Y)
sch.junction(139.70,P5_Y)
shared_limit((139.70,P5_Y))
OR_JOIN_X = 251.46  # origin for downstream bulk, decoupling and TP1

c9 = sch.place_by_pin("Device:C", "C9", "4u7", "1", (round(OR_JOIN_X + 10.16, 4), round(P5_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_4U7)
sch.wire(c9["1"][0], P5_Y, c9["1"][0], c9["1"][1])
sch.junction(c9["1"][0], P5_Y)
sch.gnd_on_pin(c9["2"], drop=0.0)

c10 = sch.place_by_pin("Device:C", "C10", "2u2", "1", (round(OR_JOIN_X + 20.32, 4), round(P5_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(c10["1"][0], round(P5_Y - 5.08, 4), c10["1"][0], c10["1"][1])
sch.power("+5V", c10["1"][0], round(P5_Y - 5.08, 4))
sch.junction(c10["1"][0], P5_Y)
sch.gnd_on_pin(c10["2"], drop=0.0)
tp_5v = add_tp("+5V", round(OR_JOIN_X + 30.48, 4), round(P5_Y - 5.08, 4))
sch.wire(tp_5v["1"][0], tp_5v["1"][1], tp_5v["1"][0], P5_Y)
sch.junction(tp_5v["1"][0], P5_Y)
u13 = sch.place_by_pin("DrifTicks:LDL212DR", "U13", "LDL212DR", "4", (317.50, P5_Y), ref_offset=(0, -10.16, ""), val_offset=(0, -8.255, ""), **LDO_META)
r5 = sch.place_by_pin("Device:R", "R5", "10k", "2", u13["5"], rot=90, ref_offset=(0, 3.175, ""), val_offset=(0, 5.08, ""), **R_10K)
sch.poly([r5["1"], (r5["1"][0], P5_Y)])
sch.junction(r5["1"][0], P5_Y)
sch.gnd_on_pin(u13["2"], drop=0.0)

V33_Y = u13["1"][1]
U14_VIN_X = 411.48
sch.wire(u13["1"][0], V33_Y, U14_VIN_X, V33_Y)

r6 = sch.place_by_pin("Device:R", "R6", "18k", "1", (363.22, round(V33_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_18K)
sch.wire(363.22, V33_Y, r6["1"][0], r6["1"][1])
sch.junction(363.22, V33_Y)
r7 = sch.place_by_pin("Device:R", "R7", "10k", "1", r6["2"], ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_10K)
sch.gnd_on_pin(r7["2"], drop=0.0)
sch.poly([u13["8"], (358.14, u13["8"][1]), (358.14, r6["2"][1]), r6["2"]])
sch.junction(363.22, r6["2"][1])
sch.label("LDO_3V3_ADJ", 358.14, r6["2"][1], justify="right bottom")

c11 = sch.place_by_pin("Device:C", "C11", "2u2", "1", (373.38, round(V33_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(373.38, round(V33_Y - 5.08, 4), c11["1"][0], c11["1"][1])
sch.power("+3V3", 373.38, round(V33_Y - 5.08, 4))
sch.junction(373.38, V33_Y)
sch.gnd_on_pin(c11["2"], drop=0.0)

r8 = sch.place_by_pin("Device:R", "R8", "1k", "1", (383.54, round(V33_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_1K)
tp_3v3 = add_tp("+3V3", 383.54, round(V33_Y - 5.08, 4))
sch.wire(383.54, round(V33_Y - 5.08, 4), r8["1"][0], r8["1"][1])
sch.junction(383.54, V33_Y)
d2 = sch.place_by_pin(
    "Device:LED", "D2", "PWR_3V3", "2", r8["2"], rot=90,
    footprint="LED_SMD:LED_0603_1608Metric", mpn="150060GS75000",
    datasheet="https://www.we-online.com/components/products/datasheet/150060GS75000.pdf",
    desc="Green 0603 SMD LED (+3V3 power indicator)",
    ref_offset=(5.08, -1.27, ""), val_offset=(6.35, 1.27, ""),
)
sch.gnd_on_pin(d2["1"], drop=0.0)

# U14: LDL212DR (+1V8 LDO, directly fed from +3V3!)
u14 = sch.place_by_pin("DrifTicks:LDL212DR", "U14", "LDL212DR", "4", (U14_VIN_X, V33_Y), ref_offset=(0, -10.16, ""), val_offset=(0, -8.255, ""), **LDO_META)
r9 = sch.place_by_pin("Device:R", "R9", "10k", "2", u14["5"], rot=90, ref_offset=(0, 3.175, ""), val_offset=(0, 5.08, ""), **R_10K)
sch.poly([r9["1"], (r9["1"][0], V33_Y)])
sch.junction(r9["1"][0], V33_Y)
sch.gnd_on_pin(u14["2"], drop=0.0)

V18_Y = u14["1"][1]
sch.wire(u14["1"][0], V18_Y, 477.52, V18_Y)

r10 = sch.place_by_pin("Device:R", "R10", "5.23k", "1", (457.20, round(V18_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_5K23)
sch.wire(457.20, V18_Y, r10["1"][0], r10["1"][1])
sch.junction(457.20, V18_Y)
r11 = sch.place_by_pin("Device:R", "R11", "10k", "1", r10["2"], ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_10K)
sch.gnd_on_pin(r11["2"], drop=0.0)
sch.poly([u14["8"], (452.12, u14["8"][1]), (452.12, r10["2"][1]), r10["2"]])
sch.junction(457.20, r10["2"][1])
sch.label("LDO_1V8_ADJ", 452.12, r10["2"][1], justify="right bottom")

c12 = sch.place_by_pin("Device:C", "C12", "2u2", "1", (467.36, round(V18_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(467.36, round(V18_Y - 5.08, 4), c12["1"][0], c12["1"][1])
sch.power("+1V8", 467.36, round(V18_Y - 5.08, 4))
sch.junction(467.36, V18_Y)
sch.gnd_on_pin(c12["2"], drop=0.0)

r30 = sch.place_by_pin("Device:R", "R30", "100R", "1", (477.52, round(V18_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_100R)
tp_1v8 = add_tp("+1V8", 477.52, round(V18_Y - 5.08, 4))
sch.wire(477.52, round(V18_Y - 5.08, 4), r30["1"][0], r30["1"][1])
sch.junction(477.52, V18_Y)
d4 = sch.place_by_pin(
    "Device:LED", "D4", "PWR_1V8", "2", r30["2"], rot=90,
    footprint="LED_SMD:LED_0603_1608Metric", mpn="150060RS75000",
    datasheet="https://www.we-online.com/components/products/datasheet/150060RS75000.pdf",
    desc="Red AlGaInP 0603 SMD LED (+1V8 power indicator)",
    ref_offset=(5.08, -1.27, ""), val_offset=(6.35, 1.27, ""),
)
sch.gnd_on_pin(d4["1"], drop=0.0)


# ===========================================================================
# BLOCK 2 (LEFT-CENTER): USB-C, STDC14 & STM32C593RET6 MCU (SIGNAL-FLOW PINOUT!)
# ===========================================================================
sch.heading("2. USB-C, STDC14 AND STM32C593RET6", 104.14, 114.30, (70, 90, 150))

U5_X, U5_Y = 304.80, 226.06
u5 = sch.place(
    "DrifTicks:STM32C593RET6", "U5", "STM32C593RET6", U5_X, U5_Y,
    footprint="DrifTicks:QFP50P1200X1200X160-64N", mpn="STM32C593RET6",
    datasheet="https://www.st.com/resource/en/datasheet/stm32c593re.pdf",
    desc="STM32C593RET6 Arm Cortex-M33 MCU, 512KB Flash, Ethernet MAC/1588, LQFP-64",
    ref_offset=(0, -3.81, ""), val_offset=(0, -0.635, ""),
)

STM_VDD_Y = 144.78
sch.wire(u5["19"][0], u5["19"][1], u5["19"][0], STM_VDD_Y)
sch.wire(u5["13"][0], u5["13"][1], u5["13"][0], STM_VDD_Y)
sch.wire(269.24, STM_VDD_Y, u5["13"][0], STM_VDD_Y)
sch.junction(u5["19"][0], STM_VDD_Y)
sch.power("+3V3", u5["19"][0], round(STM_VDD_Y - 5.08, 4))
sch.wire(u5["19"][0], round(STM_VDD_Y - 5.08, 4), u5["19"][0], STM_VDD_Y)
sch.pack_decoupling_bank(
    [("C25", "2u2", CAP_2U2), ("C26", "2u2", CAP_2U2), ("C27", "2u2", CAP_2U2), ("C28", "2u2", CAP_2U2)],
    STM_VDD_Y, 269.24, pitch=6.35
)
for cx in (269.24, 275.59, 281.94, 288.29):
    sch.junction(cx, STM_VDD_Y)

c29 = sch.place_by_pin("Device:C", "C29", "2u2", "1", (round(u5["30"][0] + 10.16, 4), 147.32), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.poly([u5["30"], (u5["30"][0], 147.32), c29["1"]])
sch.label("VCAP", round(u5["30"][0] + 0.635, 4), 147.32, justify="left bottom")
sch.gnd_on_pin(c29["2"], drop=0.0)
sch.gnd_on_pin(u5["18"], drop=0.0)

# J6: USB-C cleanly RIGHT of U19/FB3, ABOVE J7 (dead-straight into U5.PA11/PA12!)
j6 = sch.place(
    "Connector:USB_C_Receptacle_USB2.0_16P", "J6", "USB4105-GF-A", 172.72, u5["44"][1],
    footprint="Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
    mpn="USB4105-GF-A",
    datasheet="https://www.mouser.com/catalog/specsheets/Global_Connector_Technology_usb4105.pdf",
    desc="GCT USB4105-GF-A 16-pin USB 2.0 Type-C horizontal top-mount receptacle",
    ref_offset=(-2.54, -22.86, ""), val_offset=(-2.54, -20.955, ""),
)
sch.gnd_on_pin(j6["A1"], drop=0.0)
sch.wire(j6["A1"][0], j6["A1"][1], round(j6["A1"][0] + 5.08, 4), j6["A1"][1])
sch.junction(j6["A1"][0], j6["A1"][1])
sch.pwr_flag(round(j6["A1"][0] + 5.08, 4), j6["A1"][1], rot=0)

r34 = sch.place_by_pin("Device:R", "R34", "1M", "1", (j6["SH"][0], round(j6["SH"][1] + 2.54, 4)), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_1M)
sch.wire(j6["SH"][0], j6["SH"][1], r34["1"][0], r34["1"][1])
sch.gnd_on_pin(r34["2"], drop=0.0)
sch.no_connect(*j6["A8"])
sch.no_connect(*j6["B8"])

r28 = sch.place_by_pin("Device:R", "R28", "5.1k", "1", (round(j6["A5"][0] + 16.51, 4), j6["A5"][1]), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, -4.445, ""), **R_5K1)
sch.wire(j6["A5"][0], j6["A5"][1], r28["1"][0], j6["A5"][1])
sch.label("USB_CC1", round(j6["A5"][0] + 6.35, 4), j6["A5"][1], justify="left bottom")


r29 = sch.place_by_pin("Device:R", "R29", "5.1k", "1", (round(j6["B5"][0] + 16.51, 4), j6["B5"][1]), rot=90, ref_offset=(0, 2.54, ""), val_offset=(0, 4.445, ""), **R_5K1)
sch.wire(j6["B5"][0], j6["B5"][1], r29["1"][0], j6["B5"][1])
sch.label("USB_CC2", round(j6["B5"][0] + 6.35, 4), j6["B5"][1], justify="left bottom")
sch.wire(*r28["2"], *r29["2"])
sch.gnd_on_pin(r29["2"], drop=0.0)
# D11: Dual 5V ESD clamp on USB_CC1 & USB_CC2 (Review M6 — cleanly ABOVE VBUS_USB, zero overlap w/ R28/R29!)
d11 = sch.place("Device:D_TVS_Dual_AAC", "D11", "ESD7L5.0DT5G", 190.50, round(j6["A4"][1] - 15.24, 4), rot=0, ref_offset=(0, -5.08, ""), val_offset=(0, -3.175, ""), **ESD7L_META)
for pad,xcc,ycc,dy in [("1",190.50,j6["A5"][1],7.62),("2",193.04,j6["B5"][1],5.08)]:
    elbow = round(j6["A4"][1]-dy,4)
    sch.poly([d11[pad], (d11[pad][0],elbow), (xcc,elbow), (xcc,ycc)])
    sch.junction(xcc,ycc)
sch.gnd_on_pin(d11["3"], drop=0.0)

d3 = sch.place_by_pin(
    "Power_Protection:USBLC6-2SC6", "D3", "USBLC6-2SC6Y", "1", (215.90, j6["B7"][1]),
    footprint="Package_TO_SOT_SMD:SOT-23-6", mpn="USBLC6-2SC6Y",
    datasheet="https://www.st.com/resource/en/datasheet/usblc6-2.pdf",
    desc="STMicroelectronics ultra-low-cap USB 2.0 ESD protection (VBUS + D+/D-), SOT-23-6",
    ref_offset=(6.35, -7.62, "left"), val_offset=(6.35, -5.715, "left"),
)
VBUS_BUS_Y = round(j6["A4"][1] - 2.54, 4)
sch.poly([j6["A4"], (round(j6["A4"][0] + 8.89, 4), j6["A4"][1]), (round(j6["A4"][0] + 8.89, 4), VBUS_BUS_Y), (d3["5"][0], VBUS_BUS_Y), d3["5"]])
sch.poly([(round(j6["A4"][0]+12.70,4),VBUS_BUS_Y),
          (round(j6["A4"][0]+12.70,4),107.95),(30.48,107.95),(30.48,usb_feed[1]),usb_feed])
sch.junction(round(j6["A4"][0] + 12.70, 4), VBUS_BUS_Y)


sch.poly([j6["A7"], (round(j6["B7"][0] + 2.54, 4), j6["A7"][1]), (round(j6["B7"][0] + 2.54, 4), j6["B7"][1])])
sch.wire(j6["B7"][0], j6["B7"][1], d3["1"][0], j6["B7"][1])
sch.junction(round(j6["B7"][0] + 2.54, 4), j6["B7"][1])
sch.poly([j6["B6"], (round(j6["A6"][0] + 2.54, 4), j6["B6"][1]), (round(j6["A6"][0] + 2.54, 4), j6["A6"][1])])
sch.wire(j6["A6"][0], j6["A6"][1], d3["3"][0], j6["A6"][1])
sch.junction(round(j6["A6"][0] + 2.54, 4), j6["A6"][1])
sch.gnd_on_pin(d3["2"], drop=0.0)

sch.wire(d3["6"][0], d3["6"][1], u5["44"][0], u5["44"][1])
sch.wire(d3["4"][0], d3["4"][1], u5["45"][0], u5["45"][1])
sch.label("USB_DM", round(d3["6"][0] + 10.16, 4), u5["44"][1], justify="left bottom")
sch.label("USB_DP", round(d3["4"][0] + 10.16, 4), u5["45"][1], justify="left bottom")

r27 = sch.place_by_pin("Device:R", "R27", "10k", "2", (round(u5["60"][0] - 5.08, 4), u5["60"][1]), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_10K)
sch.wire(u5["60"][0], u5["60"][1], r27["2"][0], u5["60"][1])
sch.label("BOOT0", round(r27["2"][0] + 0.635, 4), u5["60"][1], justify="left bottom")
sch.gnd_on_pin(r27["1"], drop=0.0)

# J7: STDC14 — Harwin M50-3600742 (SMT vertical 2x7 1.27mm, 5.2k in stock — fixes Blocker B1 THT/SMD mismatch!)
J7_Y = round(u5["55"][1], 4)
j7 = sch.place(
    "DrifTicks:STDC14", "J7", "STDC14", 248.92, J7_Y,
    footprint="DrifTicks:Harwin_M50-3600742",
    mpn="M50-3600742",
    datasheet="https://www.harwin.com/products/M50-3600742",
    desc="Harwin M50-3600742 2x7 1.27mm vertical SMT unshrouded pin header (STDC14)",
    ref_offset=(0, -13.97, ""), val_offset=(0, -12.065, ""),
)
sch.no_connect(*j7["1"]); sch.no_connect(*j7["9"]); sch.no_connect(*j7["13"])
sch.no_connect(*j7["2"]); sch.no_connect(*j7["10"]); sch.no_connect(*j7["14"])
sch.poly([j7["3"], (round(j7["3"][0] - 5.08, 4), j7["3"][1]), (round(j7["3"][0] - 5.08, 4), round(j7["3"][1] - 5.08, 4))])
sch.power("+3V3", round(j7["3"][0] - 5.08, 4), round(j7["3"][1] - 5.08, 4))
sch.poly([j7["5"], (round(j7["5"][0] - 7.62, 4), j7["5"][1]), (round(j7["5"][0] - 7.62, 4), j7["11"][1]), j7["11"]])
sch.wire(j7["7"][0], j7["7"][1], round(j7["5"][0] - 7.62, 4), j7["7"][1])
sch.junction(round(j7["5"][0] - 7.62, 4), j7["7"][1])
sch.junction(round(j7["5"][0]-7.62,4),j7["11"][1])
sch.gnd_on_pin((round(j7["5"][0] - 7.62, 4), j7["11"][1]), drop=2.54)

for j_pin, u_pin, lbl in [("4", "46", "SWDIO"), ("6", "49", "SWCLK"), ("8", "55", "SWO"), ("12", "7", "NRST")]:
    sch.wire(j7[j_pin][0], j7[j_pin][1], u5[u_pin][0], u5[u_pin][1])
    sch.label(lbl, round(j7[j_pin][0] + 5.08, 4), j7[j_pin][1], justify="left bottom")
# C39: 100nF NRST reset filter capacitor per ST AN6274 (Review M4!)
c39 = sch.place_by_pin("Device:C", "C39", "100n", "1", (round(u5["7"][0] - 5.08, 4), round(u5["7"][1] + 5.08, 4)), rot=270, ref_offset=(-0.635, -2.54, ""), val_offset=(0, 2.54, ""), **CAP_100N)
sch.wire(c39["1"][0], u5["7"][1], c39["1"][0], c39["1"][1])
sch.junction(c39["1"][0], u5["7"][1])
sch.power("GND", *c39["2"])


# ===========================================================================
# BLOCK 2B (DIRECTLY LEFT OF U5): 10/100 ETHERNET (ARJM11 + LAN8742A) — 9 DEAD-STRAIGHT RMII WIRES!
# ===========================================================================
ETH_Y = round(U5_Y - 5.08, 4)
sch.heading("2B. 10/100 ETHERNET — ARJM11D7-009-AB-EW2 & LAN8742A-CZ-TR (DIRECT-WIRED RMII INTO STM32)", 25.40, 172.72, (15, 115, 155))

j10 = sch.place(
    "DrifTicks:ARJM11D7-009-AB-EW2", "J10", "ARJM11D7-009-AB-EW2", 43.18, ETH_Y,
    footprint="DrifTicks:ARJM11D7009ABEW2", mpn="ARJM11D7-009-AB-EW2",
    datasheet="https://abracon.com/Magnetics/lan/ARJM11.pdf",
    desc="Abracon 10/100BASE-TX RJ45 MagJack with Green/Yellow LEDs & integrated Bob Smith",
    ref_offset=(0, -21.59, ""), val_offset=(0, -19.685, ""),
)
sch.gnd_on_pin(j10["P8"], drop=0.0)
sch.no_connect(*j10["P7"])

u19 = sch.place(
    "DrifTicks:LAN8742A-CZ-TR", "U19", "LAN8742A-CZ-TR", 127.00, ETH_Y,
    footprint="DrifTicks:QFN50P400X400X100-25N-D", mpn="LAN8742A-CZ-TR",
    datasheet="https://ww1.microchip.com/downloads/en/DeviceDoc/DS_LAN8742_00001989A.pdf",
    desc="Microchip 10/100BASE-TX RMII Ethernet PHY, SQFN-24",
    ref_offset=(-3.81, -5.08, ""), val_offset=(-3.81, -3.175, ""),
)
sch.gnd_on_pin(u19["25"], drop=0.0)
sch.no_connect(*u19["4"]); sch.no_connect(*u19["14"]); sch.no_connect(*u19["10"])

ETH_3V3_FILT_Y = round(ETH_Y - 33.02, 4)
sch.wire(u19["19"][0], u19["19"][1], u19["19"][0], ETH_3V3_FILT_Y)
sch.wire(64.77, ETH_3V3_FILT_Y, u19["19"][0], ETH_3V3_FILT_Y)
sch.label("VDD_ETH_3V3", 91.44, ETH_3V3_FILT_Y, justify="left bottom")
fb3 = sch.place_by_pin("Device:FerriteBead_Small", "FB3", "BLM18HE152SN1D", "2", (111.76, round(ETH_3V3_FILT_Y - 2.54, 4)), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **FB_META)
sch.wire(111.76, ETH_3V3_FILT_Y, fb3["2"][0], fb3["2"][1])
sch.junction(111.76, ETH_3V3_FILT_Y)
sch.power("+3V3", fb3["1"][0], fb3["1"][1])
sch.pwr_flag(111.76, round(ETH_3V3_FILT_Y + 2.54, 4), rot=180)
sch.wire(111.76, ETH_3V3_FILT_Y, 111.76, round(ETH_3V3_FILT_Y + 2.54, 4))
c33 = sch.place_by_pin("Device:C", "C33", "2u2", "1", (104.14, round(ETH_3V3_FILT_Y + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(104.14, ETH_3V3_FILT_Y, c33["1"][0], c33["1"][1])
sch.junction(104.14, ETH_3V3_FILT_Y)
sch.gnd_on_pin(c33["2"], drop=0.0)

VDDCR_Y = round(ETH_Y - 38.10, 4)
sch.wire(u19["9"][0], u19["9"][1], u19["9"][0], VDDCR_Y)
sch.power("+3V3", u19["9"][0], VDDCR_Y)
c32 = sch.place_by_pin("Device:C", "C32", "2u2", "1", (156.21, round(VDDCR_Y + 2.54, 4)), ref_offset=(1.905, -1.27, "left"), val_offset=(1.905, 1.27, "left"), **CAP_2U2)
sch.power("+3V3", 156.21, VDDCR_Y)
sch.wire(156.21, VDDCR_Y, c32["1"][0], c32["1"][1])
sch.gnd_on_pin(c32["2"], drop=0.0)

sch.poly([u19["6"], (u19["6"][0], VDDCR_Y), (147.32, VDDCR_Y)])
sch.label("ETH_VDDCR", round(u19["6"][0] + 1.27, 4), VDDCR_Y, justify="left bottom")
c34 = sch.place_by_pin("Device:C", "C34", "2u2", "1", (138.43, round(VDDCR_Y + 2.54, 4)), ref_offset=(1.905, -1.27, "left"), val_offset=(1.905, 1.27, "left"), **CAP_2U2)
sch.wire(c34["1"][0], VDDCR_Y, c34["1"][0], c34["1"][1])
sch.junction(c34["1"][0], VDDCR_Y)
sch.gnd_on_pin(c34["2"], drop=0.0)
c35 = sch.place_by_pin("Device:C", "C35", "470p", "1", (147.32, round(VDDCR_Y + 2.54, 4)), ref_offset=(1.905, -1.27, "left"), val_offset=(1.905, 1.27, "left"), **CAP_470P)
sch.wire(c35["1"][0], VDDCR_Y, c35["1"][0], c35["1"][1])
sch.gnd_on_pin(c35["2"], drop=0.0)

r41 = sch.place_by_pin("Device:R", "R41", "12.1k", "1", (round(u19["24"][0] - 5.08, 4), u19["24"][1]), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_12K1)
sch.wire(u19["24"][0], u19["24"][1], r41["1"][0], u19["24"][1])
sch.gnd_on_pin(r41["2"], drop=0.0)

sch.wire(j10["P1"][0], j10["P1"][1], u19["21"][0], u19["21"][1])
sch.wire(j10["P2"][0], j10["P2"][1], u19["20"][0], u19["20"][1])
sch.wire(j10["P3"][0], j10["P3"][1], u19["23"][0], u19["23"][1])
sch.wire(j10["P6"][0], j10["P6"][1], u19["22"][0], u19["22"][1])
sch.label("ETH_TDP", round(j10["P1"][0] + 1.27, 4), j10["P1"][1], justify="left bottom")
sch.label("ETH_TDN", round(j10["P2"][0] + 1.27, 4), j10["P2"][1], justify="left bottom")
sch.label("ETH_RDP", round(j10["P3"][0] + 1.27, 4), j10["P3"][1], justify="left bottom")
sch.label("ETH_RDN", round(j10["P6"][0] + 1.27, 4), j10["P6"][1], justify="left bottom")

for r_ref, rx_x, py_y in [("R42", 73.66, j10["P1"][1]), ("R43", 82.55, j10["P2"][1]), ("R44", 91.44, j10["P3"][1]), ("R45", 100.33, j10["P6"][1])]:
    r_term = sch.place_by_pin("Device:R", r_ref, "49.9R", "1", (rx_x, round(ETH_3V3_FILT_Y + 2.54, 4)), rot=0, ref_offset=(-1.905, -1.27, "right"), val_offset=(-1.905, 1.27, "right"), **R_49R9)
    sch.wire(rx_x, ETH_3V3_FILT_Y, rx_x, r_term["1"][1])
    sch.junction(rx_x, ETH_3V3_FILT_Y)
    sch.wire(rx_x, r_term["2"][1], rx_x, py_y)
    sch.junction(rx_x, py_y)

sch.poly([j10["P4"], (71.12, j10["P4"][1]), (71.12,201.93),(64.77,201.93),(64.77,ETH_3V3_FILT_Y)])
sch.poly([j10["P5"], (71.12, j10["P5"][1]), (71.12, j10["P4"][1])])
sch.junction(71.12, j10["P4"][1])
c36 = sch.place_by_pin("Device:C", "C36", "2u2", "1", (58.42, round(ETH_3V3_FILT_Y + 2.54, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **CAP_2U2)
sch.poly([(64.77, ETH_3V3_FILT_Y), (58.42, ETH_3V3_FILT_Y), c36["1"]])
sch.junction(64.77, ETH_3V3_FILT_Y)
sch.gnd_on_pin(c36["2"], drop=0.0)

r46 = sch.place_by_pin("Device:R", "R46", "470R", "2", (round(u19["3"][0] - 10.16, 4), u19["3"][1]), rot=90, ref_offset=(0, -4.445, ""), val_offset=(0, -2.54, ""), **R_470R)
sch.wire(u19["3"][0], u19["3"][1], r46["2"][0], u19["3"][1])
sch.wire(j10["P9"][0], j10["P9"][1], r46["1"][0], j10["P9"][1])
sch.wire(j10["P10"][0], j10["P10"][1], 73.66, j10["P10"][1])
sch.gnd_on_pin((73.66, j10["P10"][1]), drop=0.0)
# R58: 10k pull-down on LED1/REGOFF (Review M4 — routed cleanly below LED2 into open pocket above RBIAS!)
r58 = sch.place_by_pin("Device:R", "R58", "10k", "2", (round(u19["3"][0] - 2.54, 4), round(u19["3"][1] + 7.62, 4)), rot=90, ref_offset=(-1.27, -2.54, ""), val_offset=(-2.54, 2.54, ""), **R_10K)
sch.wire(round(u19["3"][0] - 2.54, 4), u19["3"][1], r58["2"][0], r58["2"][1])
sch.junction(round(u19["3"][0] - 2.54, 4), u19["3"][1])
sch.gnd_on_pin(r58["1"], drop=0.0)

r47 = sch.place_by_pin("Device:R", "R47", "470R", "1", (round(j10["P11"][0] + 7.62, 4), 248.92), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_470R)
sch.poly([j10["P11"], (66.04,j10["P11"][1]),(66.04,248.92),r47["1"]])
sch.power("+3V3", round(r47["2"][0] + 2.54, 4), r47["2"][1])
sch.wire(r47["2"][0], r47["2"][1], round(r47["2"][0] + 2.54, 4), r47["2"][1])

sch.poly([j10["P12"], (82.55, j10["P12"][1]), (82.55, u19["2"][1]), u19["2"]])
r48 = sch.place_by_pin("Device:R", "R48", "10k", "1", (78.74, round(j10["P12"][1] + 5.08, 4)), rot=90, ref_offset=(0, 2.54, ""), val_offset=(0, 4.445, ""), **R_10K)
sch.wire(78.74, j10["P12"][1], 78.74, r48["1"][1])
sch.junction(78.74, j10["P12"][1])
sch.power("+3V3", round(r48["2"][0] + 2.54, 4), r48["2"][1])
sch.wire(r48["2"][0], r48["2"][1], round(r48["2"][0] + 2.54, 4), r48["2"][1])

sch.wire(u19["5"][0], u19["5"][1], round(u19["5"][0] + 10.16, 4), u19["5"][1])
sch.label("CLK_50M_PHY", round(u19["5"][0] + 10.16, 4), u19["5"][1], justify="right bottom")

# ALL 9 ETHERNET RMII/SMI/nRST WIRES: DEAD-STRAIGHT DIRECT WIRES FROM U19 INTO U5!!
eth_direct = [
    ("16", "34", "ETH_TXEN",   177.80, "up"),
    ("17", "33", "ETH_TXD0",   193.04, "up"),
    ("18", "36", "ETH_TXD1",   208.28, "up"),
    ("11", "23", "ETH_CRS_DV", 223.52, "up"),
    ("8",  "24", "ETH_RXD0",   177.80, "dn"),
    ("7",  "25", "ETH_RXD1",   193.04, "dn"),
    ("12", "16", "ETH_MDIO",   None,   None),
    ("13", "9",  "ETH_MDC",    208.28, "dn"),
    ("15", "8",  "ETH_NRST",   None,   None),
]
for p19, p5, net_nm, tpx, tpdir in eth_direct:
    sch.wire(u19[p19][0], u19[p19][1], u5[p5][0], u5[p5][1])
    sch.label(net_nm, round(u5[p5][0] - 2.54, 4), u5[p5][1], justify="right bottom")
    if tpx is not None:
        if tpdir == "up":
            tpy = round(u19["16"][1] - 5.08, 4)
            add_tp(net_nm[4:], tpx, tpy, rot=0)
            sch.wire(tpx, u19[p19][1], tpx, tpy)
            sch.junction(tpx, u19[p19][1])
        else:
            tpy = round(u19["15"][1] + 7.62, 4)
            add_tp(net_nm[4:], tpx, tpy, rot=180)
            sch.wire(tpx, u19[p19][1], tpx, tpy)
            sch.junction(tpx, u19[p19][1])

# MODE[2:0] = 111. Reinforce internal pulls at PHY reset.
for ref, phy_pin, xpos in [("R64", "11", 182.88), ("R65", "8", 198.12), ("R66", "7", 213.36)]:
    strap = sch.place_by_pin("Device:R", ref, "10k", "1",
        (xpos, round(u19["16"][1]-12.70,4)), rot=0, **R_10K)
    sch.power("+3V3", *strap["1"])
    sch.wire(*strap["2"], xpos, u19[phy_pin][1])
    sch.junction(xpos, u19[phy_pin][1])

# R50 (1.5k MDIO pull-up) & R51 (10k nRST pull-down) cleanly BELOW ETH_NRST (zero crossings with RMII bus!)
r50 = sch.place_by_pin("Device:R", "R50", "1.5k", "1", (223.52, round(u19["15"][1] + 5.08, 4)), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_1K5)
sch.wire(223.52, u19["12"][1], 223.52, r50["1"][1])
sch.junction(223.52, u19["12"][1])
sch.power("+3V3", round(r50["2"][0] + 2.54, 4), r50["2"][1])
sch.wire(r50["2"][0], r50["2"][1], round(r50["2"][0] + 2.54, 4), r50["2"][1])

# R51 (10k pull-DOWN to GND): guarantees LAN8742A stays held in hardware reset until STM32 PC0 releases it after 50 MHz clock is stable!
r51 = sch.place_by_pin("Device:R", "R51", "10k", "1", (246.38, round(u19["15"][1] + 5.08, 4)), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_10K)
sch.wire(246.38, u19["15"][1], 246.38, r51["1"][1])
sch.junction(246.38, u19["15"][1])
sch.gnd_on_pin(r51["2"], drop=0.0)

# Clean labeled cross-board hops on U5 ONLY for genuinely long (>250 mm) clocks & far-right BNCs!
for pnum, net_nm, side in [
    ("15", "CLK_50M_MAC",      "L"),
    ("5",  "CLK_25M_HSE",      "R"),
    ("14", "CLK_10M_TIM2_ETR", "R"),
    ("42", "CLK_10M_TIM5_ETR", "R"),
    ("41", "SAMP_CLK_IN",      "R"),
    ("50", "LOCAL_1PPS_IN",    "R"),
    ("37", "TRIG_OUT_IN",      "R"),
]:
    px, py = u5[pnum]
    if side == "L":
        ex = round(px - 15.24, 4)
        sch.wire(px, py, ex, py)
        sch.label(net_nm, ex, py, justify="left bottom")
    else:
        ex = round(px + 15.24, 4)
        sch.wire(px, py, ex, py)
        sch.label(net_nm, ex, py, justify="right bottom")

wired_u5 = {
    "19","32","48","64","13","30","18","31","47","63","12",
    "44","45","60","46","49","55","7",
    "15","34","33","36","23","24","25","16","9","8",
    "52","51","29","27","26",
    "5","6","14","42","20","41","50","37",
    "58","59","62","61","56","38","39","40","53",
}
for pnum, pxy in u5.items():
    if pnum not in wired_u5:
        sch.no_connect(*pxy)
sch.no_connect(*u5["6"])


# ===========================================================================
# BLOCK 3 (UPPER-RIGHT): DAC60501 + SHT40 + VCXO + 1V8 BUF + CDCE913 + PCA9306
# ===========================================================================
B3_DX = 256.54
B3_DY = 109.22
sch.heading("3. CLOCK TREE & DPLL — DAC60501 + SHT40 + 10 MHz VCXO + 1V8 BUF + CDCE913 & PCA9306 I2C", 381.00, 114.30, (0, 100, 210))

u7 = sch.place(
    "DrifTicks:DAC60501MDGSR", "U7", "DAC60501MDGSR", round(154.94 + B3_DX, 4), round(55.88 + B3_DY, 4),
    footprint="DrifTicks:SOP50P490X110-10N", mpn="DAC60501MDGSR",
    datasheet="https://www.ti.com/lit/ds/symlink/dac60501.pdf",
    desc="12-bit voltage-output DAC with 2.5V internal ref, midscale POR, VSSOP-10",
    ref_offset=(-4.445, -2.54, ""), val_offset=(-4.445, 0, ""),
)
sch.wire(u7["1"][0], u7["1"][1], u7["1"][0], round(33.02 + B3_DY, 4))
sch.power("+3V3", u7["1"][0], round(33.02 + B3_DY, 4))
c13 = sch.place_by_pin("Device:C", "C13", "2u2", "1", (round(u7["1"][0] + 7.62, 4), round(35.56 + B3_DY, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(u7["1"][0], round(35.56 + B3_DY, 4))
sch.wire(u7["1"][0], round(35.56 + B3_DY, 4), c13["1"][0], c13["1"][1])
sch.gnd_on_pin(c13["2"], drop=0.0)
sch.gnd_on_pin(u7["4"], drop=0.0)
c14 = sch.place_by_pin("Device:C", "C14", "2u2", "1", (u7["10"][0], round(u7["10"][1] + 2.54, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **CAP_2U2)
sch.wire(u7["10"][0], u7["10"][1], c14["1"][0], c14["1"][1])
sch.gnd_on_pin(c14["2"], drop=0.0)
tp_vref = add_tp("DAC_VREF", round(u7["10"][0] + 10.16, 4), round(u7["10"][1] + 2.54, 4), rot=270, ref_off=(5.08, -1.27, "left"), val_off=(5.08, 1.27, "left"))
sch.wire(u7["10"][0], round(u7["10"][1] + 2.54, 4), tp_vref["1"][0], tp_vref["1"][1])
sch.junction(u7["10"][0], round(u7["10"][1] + 2.54, 4))
sch.label("DAC_VREFIO", round(u7["10"][0] + 1.27, 4), round(u7["10"][1] + 2.54, 4), justify="left bottom")
sch.power("+3V3", u7["5"][0], u7["5"][1])
sch.gnd_on_pin(u7["7"], drop=0.0)
sch.no_connect(*u7["3"]); sch.no_connect(*u7["9"])

VC_Y = u7["2"][1]
r12 = sch.place_by_pin("Device:R", "R12", "0R", "1", (round(172.72 + B3_DX, 4), VC_Y), rot=90, ref_offset=(0, -3.175, ""), val_offset=(0, 3.175, ""), **R_0R)
sch.wire(u7["2"][0], VC_Y, r12["1"][0], VC_Y)
r13 = sch.place_by_pin("Device:R", "R13", "1k", "1", (round(190.50 + B3_DX, 4), VC_Y), rot=90, ref_offset=(0, -3.175, ""), val_offset=(0, 3.175, ""), **R_1K)
sch.wire(r12["2"][0], VC_Y, r13["1"][0], VC_Y)
sch.label("DAC_VOUT", round(r12["2"][0] + 0.635, 4), VC_Y, justify="left bottom")

# DIRECT WIRE: STM32_DAC_OUT (U5.20) -> jogs cleanly below C14 -> R56 (real KiCad DNP!) -> DAC_VOUT!
r56_x = round(r12["2"][0] + 5.08, 4)
r56 = sch.place_by_pin("Device:R", "R56", "0R (DNP)", "1", (r56_x, round(VC_Y + 5.08, 4)), rot=0, dnp=True, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_0R)
sch.wire(r56_x, VC_Y, r56["1"][0], r56["1"][1])
sch.junction(r56_x, VC_Y)
sch.poly([u5["20"], (398.78, u5["20"][1]), (398.78, 193.04), (r56["2"][0], 193.04), r56["2"]])
sch.label("STM32_DAC_OUT", round(u5["20"][0] + 5.08, 4), u5["20"][1], justify="left bottom")

c15_x = round(203.20 + B3_DX, 4)
c15 = sch.place_by_pin("Device:C", "C15", "2u2", "1", (c15_x, round(VC_Y + 2.54, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **CAP_2U2)
sch.wire(r13["2"][0], VC_Y, round(208.28 + B3_DX, 4), VC_Y)
sch.junction(c15_x, VC_Y)
sch.wire(c15_x, VC_Y, c15["1"][0], c15["1"][1])
sch.gnd_on_pin(c15["2"], drop=0.0)
sch.label("VCXO_VC", round(r13["2"][0] + 3.175, 4), VC_Y, justify="left bottom")
tp_vc = add_tp("VCXO_VC", round(r13["2"][0] + 2.54, 4), round(VC_Y - 7.62, 4), rot=90, ref_off=(-6.985, -1.27, ""), val_off=(-6.985, 1.27, ""))
sch.wire(round(r13["2"][0] + 2.54, 4), round(VC_Y - 7.62, 4), round(r13["2"][0] + 2.54, 4), VC_Y)
sch.junction(round(r13["2"][0] + 2.54, 4), VC_Y)

y1 = sch.place_by_pin(
    "DrifTicks:XLH53V010.000000I", "Y1", "XLH53V010.000000I", "1", (round(208.28 + B3_DX, 4), VC_Y),
    footprint="DrifTicks:XLH53V010000000I", mpn="XLH53V010.000000I",
    datasheet="https://www.renesas.com/us/en/document/dst/xl-datasheet",
    desc="10 MHz 3.3V LVCMOS quartz-based PLL VCXO, +/-50 ppm APR, 5.0x3.2mm",
    ref_offset=(-4.445, -2.54, ""), val_offset=(-4.445, 0, ""),
)
Y1_RAIL_Y = round(33.02 + B3_DY, 4)
fb2 = sch.place_by_pin("Device:FerriteBead_Small", "FB2", "BLM18HE152SN1D", "2", (y1["6"][0], round(Y1_RAIL_Y - 2.54, 4)), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **FB_META)
sch.wire(y1["6"][0], y1["6"][1], fb2["2"][0], fb2["2"][1])
sch.power("+3V3", fb2["1"][0], fb2["1"][1])
sch.pwr_flag(round(y1["6"][0] - 20.32, 4), Y1_RAIL_Y, rot=180)
sch.wire(round(y1["6"][0] - 20.32, 4), Y1_RAIL_Y, y1["6"][0], Y1_RAIL_Y)
sch.junction(y1["6"][0], Y1_RAIL_Y)
sch.label("VDD_VCXO", round(y1["6"][0] - 5.08, 4), Y1_RAIL_Y, justify="right bottom")
sch.pack_decoupling_bank([("C16", "10n", CAP_10N), ("C17", "2u2", CAP_2U2)], Y1_RAIL_Y, round(y1["6"][0] - 15.24, 4), pitch=7.62)
sch.junction(round(y1["6"][0] - 15.24, 4), Y1_RAIL_Y)
sch.junction(round(y1["6"][0] - 7.62, 4), Y1_RAIL_Y)
sch.gnd_on_pin(y1["3"], drop=0.0)
sch.no_connect(*y1["2"]); sch.no_connect(*y1["5"])

CLK10_Y = y1["4"][1]
u9 = sch.place_by_pin("74xGxx:74LVC1G34", "U9", "SN74LVC1G34", "2", (round(246.38 + B3_DX, 4), CLK10_Y), ref_offset=(2.54, 6.35, "left"), val_offset=(2.54, 8.255, "left"), **BUF_META)
sch.wire(y1["4"][0], CLK10_Y, u9["2"][0], CLK10_Y)
sch.label("CLK_10M_VCXO", round(246.38 + B3_DX, 4), round(21.59 + B3_DY, 4), justify="left bottom")
tp_10m = add_tp("CLK_10M", round(243.84 + B3_DX, 4), round(CLK10_Y + 5.08, 4), rot=180,ref_off=(6.35,3.81,""),val_off=(6.35,5.715,""))
sch.wire(round(243.84 + B3_DX, 4), CLK10_Y, round(243.84 + B3_DX, 4), round(CLK10_Y + 5.08, 4))

ETR_TAP_X = round(241.30 + B3_DX, 4)
ETR2_Y = round(CLK10_Y + 17.78, 4)
ETR5_Y = round(CLK10_Y + 25.40, 4)
sch.poly([(ETR_TAP_X, CLK10_Y), (ETR_TAP_X, ETR5_Y)])
sch.junction(ETR_TAP_X, CLK10_Y)
r54 = sch.place_by_pin("Device:R", "R54", "0R (DNP)", "1", (round(ETR_TAP_X + 2.54, 4), ETR2_Y), rot=90, dnp=True, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_0R)
sch.wire(ETR_TAP_X, ETR2_Y, r54["1"][0], ETR2_Y)
sch.junction(ETR_TAP_X, ETR2_Y)
sch.wire(r54["2"][0], ETR2_Y, round(r54["2"][0] + 21.59, 4), ETR2_Y)
sch.label("CLK_10M_TIM2_ETR", round(r54["2"][0] + 21.59, 4), ETR2_Y, justify="right bottom")
r55 = sch.place_by_pin("Device:R", "R55", "0R (DNP)", "1", (round(ETR_TAP_X + 2.54, 4), ETR5_Y), rot=90, dnp=True, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_0R)
sch.wire(ETR_TAP_X, ETR5_Y, r55["1"][0], ETR5_Y)
sch.wire(r55["2"][0], ETR5_Y, round(r55["2"][0] + 21.59, 4), ETR5_Y)
sch.label("CLK_10M_TIM5_ETR", round(r55["2"][0] + 21.59, 4), ETR5_Y, justify="right bottom")

sch.no_connect(*u9["1"])
sch.gnd_on_pin(u9["3"], drop=0.0)
sch.power("+1V8", u9["5"][0], round(u9["5"][1] - 10.16, 4))
sch.wire(u9["5"][0], u9["5"][1], u9["5"][0], round(u9["5"][1] - 10.16, 4))
c18 = sch.place_by_pin("Device:C", "C18", "2u2", "1", (round(u9["5"][0] + 10.16, 4), round(u9["5"][1] - 7.62, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(u9["5"][0], round(u9["5"][1] - 7.62, 4))
sch.wire(u9["5"][0], round(u9["5"][1] - 7.62, 4), c18["1"][0], c18["1"][1])
sch.gnd_on_pin(c18["2"], drop=0.0)

u6 = sch.place_by_pin(
    "DrifTicks:CDCE913PWR", "U6", "CDCE913PWR", "1", (round(287.02 + B3_DX, 4), CLK10_Y),
    footprint="DrifTicks:SOP65P640X120-14N", mpn="CDCE913PWR",
    datasheet="https://www.ti.com/lit/ds/symlink/cdce913.pdf",
    desc="Programmable 1-PLL 3-output LVCMOS clock synthesizer, TSSOP-14",
    ref_offset=(-4.445, -2.54, ""), val_offset=(-4.445, 0, ""),
)
sch.wire(u9["4"][0], CLK10_Y, u6["1"][0], CLK10_Y)
sch.label("CLK_10M_1V8", round(u9["4"][0]+1.905,4), CLK10_Y, justify="left bottom")
tp_10m_1v8 = add_tp("10M_1V8", round(u9["4"][0] + 1.27, 4), round(CLK10_Y - 5.08, 4), rot=0, ref_off=(3.81,-5.08,""),val_off=(3.81,-6.985,""))
sch.wire(round(u9["4"][0] + 1.27, 4), CLK10_Y, round(u9["4"][0] + 1.27, 4), round(CLK10_Y - 5.08, 4))
sch.junction(round(u9["4"][0] + 1.27, 4), CLK10_Y)
sch.no_connect(*u6["14"]); sch.no_connect(*u6["4"]); sch.no_connect(*u6["2"])

sch.wire(u6["3"][0], u6["3"][1], u6["3"][0], round(33.02 + B3_DY, 4))
sch.power("+1V8", u6["3"][0], round(33.02 + B3_DY, 4))
c19 = sch.place_by_pin("Device:C", "C19", "2u2", "1", (round(u6["3"][0] - 6.35, 4), round(35.56 + B3_DY, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **CAP_2U2)
sch.junction(u6["3"][0], round(35.56 + B3_DY, 4))
sch.wire(u6["3"][0], round(35.56 + B3_DY, 4), c19["1"][0], c19["1"][1])
sch.gnd_on_pin(c19["2"], drop=0.0)

sch.wire(u6["6"][0], u6["6"][1], u6["6"][0], round(33.02 + B3_DY, 4))
sch.power("+3V3", u6["6"][0], round(33.02 + B3_DY, 4))
c20 = sch.place_by_pin("Device:C", "C20", "2u2", "1", (round(u6["6"][0] + 6.35, 4), round(35.56 + B3_DY, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(u6["6"][0], round(35.56 + B3_DY, 4))
sch.wire(u6["6"][0], round(35.56 + B3_DY, 4), c20["1"][0], c20["1"][1])
sch.gnd_on_pin(c20["2"], drop=0.0)
sch.gnd_on_pin(u6["5"], drop=0.0)

for r_ref, u6_p, net_nm, tp_nm in [("R15", "9", "CLK_50M_MAC", "50M_MAC"), ("R16", "8", "CLK_50M_PHY", "50M_PHY"), ("R14", "11", "CLK_25M_HSE", "25M_HSE")]:
    rs = sch.place_by_pin("Device:R", r_ref, "33R", "1", (round(u6[u6_p][0] + 2.54, 4), u6[u6_p][1]), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_33R)
    sch.wire(u6[u6_p][0], u6[u6_p][1], rs["1"][0], rs["1"][1])
    tp_c = add_tp(tp_nm, round(rs["2"][0] + 15.24, 4), rs["2"][1], rot=270, ref_off=(5.08, -1.27, "left"), val_off=(5.08, 1.27, "left"))
    sch.wire(rs["2"][0], rs["2"][1], tp_c["1"][0], tp_c["1"][1])
    sch.label(net_nm, round(rs["2"][0] + 0.635, 4), rs["2"][1], justify="left bottom")

# U15: PCA9306 I2C Translator (mirror="y" -> SCL2/SDA2 on LEFT, SCL1/SDA1 on RIGHT, aligned DEAD-STRAIGHT with U5!)
u15 = sch.place_by_pin(
    "Interface:PCA9306", "U15", "PCA9306DCUR", "6", (round(205.74 + B3_DX, 4), u5["58"][1]), mirror="y",
    footprint="Package_SO:VSSOP-8_2.3x2mm_P0.5mm", mpn="PCA9306DCUR",
    datasheet="https://www.ti.com/lit/ds/symlink/pca9306.pdf",
    desc="Dual bidirectional I2C voltage-level translator (3V3 <-> 1V8), VSSOP-8",
    ref_offset=(0, 16.51, ""), val_offset=(0, 18.415, ""),
)
sch.gnd_on_pin(u15["1"], drop=0.0)
sch.power("+1V8", u15["2"][0], round(u15["2"][1] - 2.54, 4))
sch.wire(u15["2"][0], u15["2"][1], u15["2"][0], round(u15["2"][1] - 2.54, 4))
sch.poly([u15["8"], (round(u15["8"][0] - 2.54, 4), u15["8"][1]), (round(u15["8"][0] - 2.54, 4), u15["7"][1]), u15["7"]])
sch.junction(round(u15["8"][0] - 2.54, 4), u15["7"][1])
# Review M2: Restore TI-mandated R17=200k + C21=100nF (datasheet-mandated RC timing -> tau = 20 ms!)
r17 = sch.place_by_pin("Device:R", "R17", "200k", "2", (round(u15["8"][0] - 2.54, 4), u15["7"][1]), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_200K)
sch.power("+3V3", r17["1"][0], r17["1"][1])
c21 = sch.place_by_pin("Device:C", "C21", "100n", "1", (round(u15["8"][0] - 12.70, 4), u15["7"][1]), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_100N)
sch.wire(round(u15["8"][0] - 2.54, 4), u15["7"][1], round(u15["8"][0] - 17.78, 4), u15["7"][1])
sch.junction(round(u15["8"][0] - 12.70, 4), u15["7"][1])
sch.gnd_on_pin(c21["2"], drop=0.0)
sch.pwr_flag(round(u15["8"][0] - 17.78, 4), u15["7"][1], rot=180)
sch.label("PCA_VREF2", round(u15["8"][0] - 7.62, 4), u15["7"][1], justify="bottom")

# DIRECT DEAD-STRAIGHT I2C_3V3_SCL & I2C_3V3_SDA from U5.PB6/PB7 -> U7, U21 (SHT40), and U15 (PCA9306)!
sch.wire(u5["58"][0], u5["58"][1], u15["6"][0], u15["6"][1])
sch.wire(u5["59"][0], u5["59"][1], u15["5"][0], u15["5"][1])
sch.label("I2C_3V3_SCL", round(u5["58"][0] + 5.08, 4), u5["58"][1], justify="left bottom")
sch.label("I2C_3V3_SDA", round(u5["59"][0] + 5.08, 4), u5["59"][1], justify="left bottom")

I2C3_X_SDA = round(u7["8"][0] - 5.08, 4)
I2C3_X_SCL = round(u7["6"][0] - 2.54, 4)
sch.poly([u7["6"], (I2C3_X_SCL, u7["6"][1]), (I2C3_X_SCL, u15["6"][1])])
sch.junction(I2C3_X_SCL, u15["6"][1])
sch.poly([u7["8"], (I2C3_X_SDA, u7["8"][1]), (I2C3_X_SDA, u15["5"][1])])
sch.junction(I2C3_X_SDA, u15["5"][1])

r19 = sch.place_by_pin("Device:R", "R19", "4.7k", "1", (368.30, round(u15["5"][1] + 5.08, 4)), rot=90, ref_offset=(0, 2.54, ""), val_offset=(0, 4.445, ""), **R_4K7)
sch.wire(368.30, u15["5"][1], 368.30, r19["1"][1])
sch.junction(368.30, u15["5"][1])
sch.power("+3V3", round(r19["2"][0] + 2.54, 4), r19["2"][1])
sch.wire(r19["2"][0], r19["2"][1], round(r19["2"][0] + 2.54, 4), r19["2"][1])
r18 = sch.place_by_pin("Device:R", "R18", "4.7k", "2", (373.38, u15["6"][1]), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_4K7)
sch.junction(373.38, u15["6"][1])
sch.power("+3V3", r18["1"][0], r18["1"][1])

tp_i2c3_scl = add_tp("I2C3_SCL", 424.18, 199.39, ref_off=(3.81,-1.27,"left"),val_off=(3.81,0.635,"left"))
sch.wire(tp_i2c3_scl["1"][0], tp_i2c3_scl["1"][1], tp_i2c3_scl["1"][0], u15["6"][1])
sch.junction(tp_i2c3_scl["1"][0], u15["6"][1])
tp_i2c3_sda = add_tp("I2C3_SDA", round(u15["5"][0] - 27.94, 4), round(u15["5"][1] + 5.08, 4), rot=180)
sch.wire(tp_i2c3_sda["1"][0], tp_i2c3_sda["1"][1], tp_i2c3_sda["1"][0], u15["5"][1])
sch.junction(tp_i2c3_sda["1"][0], u15["5"][1])

u21 = sch.place(
    "Sensor_Humidity:SHT4x", "U21", "SHT40-AD1B-R2", 408.94, round(u15["5"][1] + 22.86, 4),
    footprint="Sensor_Humidity:Sensirion_DFN-4_1.5x1.5mm_P0.8mm_SHT4x_NoCentralPad",
    mpn="SHT40-AD1B-R2",
    datasheet="https://sensirion.com/media/documents/33FD6951/662A5A3A/HT_DS_Datasheet_SHT4x.pdf",
    desc="Sensirion SHT40 I2C temperature/humidity sensor (addr 0x44, VCXO thermal monitor)",
    ref_offset=(0, 12.70, ""), val_offset=(0, 14.605, ""),
)
sch.poly([u21["2"], (round(u21["2"][0] - 2.54, 4), u21["2"][1]), (round(u21["2"][0] - 2.54, 4), u15["6"][1])])
sch.junction(round(u21["2"][0] - 2.54, 4), u15["6"][1])
sch.poly([u21["1"], (round(u21["1"][0] - 5.08, 4), u21["1"][1]), (round(u21["1"][0] - 5.08, 4), u15["5"][1])])
sch.junction(round(u21["1"][0] - 5.08, 4), u15["5"][1])
sch.wire(u21["3"][0], u21["3"][1], u21["3"][0], round(u21["3"][1] - 5.08, 4))
sch.power("+3V3", u21["3"][0], round(u21["3"][1] - 5.08, 4))
c38 = sch.place_by_pin("Device:C", "C38", "2u2", "1", (round(u21["3"][0] + 10.16, 4), round(u21["3"][1] - 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(u21["3"][0], round(u21["3"][1] - 2.54, 4), c38["1"][0], c38["1"][1])
sch.junction(u21["3"][0], round(u21["3"][1] - 2.54, 4))
sch.gnd_on_pin(c38["2"], drop=0.0)
sch.gnd_on_pin(u21["4"], drop=0.0)

I2C18_X_SCL = round(u6["12"][0] - 11.43, 4)
I2C18_X_SDA = round(I2C18_X_SCL + 2.54, 4)
sch.poly([u15["3"], (I2C18_X_SCL, u15["3"][1]), (I2C18_X_SCL, u6["12"][1]), u6["12"]])
sch.poly([u15["4"], (I2C18_X_SDA, u15["4"][1]), (I2C18_X_SDA, u6["13"][1]), u6["13"]])
sch.label("I2C_1V8_SCL", round(u15["3"][0] + 2.54, 4), u15["3"][1], justify="left bottom")
sch.label("I2C_1V8_SDA", round(u15["4"][0] + 2.54, 4), u15["4"][1], justify="left bottom")
r20 = sch.place_by_pin("Device:R", "R20", "4.7k", "2", (round(I2C18_X_SCL - 5.08, 4), u15["3"][1]), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_4K7)
sch.junction(r20["2"][0], u15["3"][1])
sch.power("+1V8", r20["1"][0], r20["1"][1])
r21 = sch.place_by_pin("Device:R", "R21", "4.7k", "2", (round(I2C18_X_SDA + 5.08, 4), u15["4"][1]), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_4K7)
sch.wire(I2C18_X_SDA, u15["4"][1], r21["2"][0], u15["4"][1])
sch.junction(I2C18_X_SDA, u15["4"][1])
sch.power("+1V8", r21["1"][0], r21["1"][1])
tp_i2c18_scl = add_tp("I2C18_SCL", round(u15["3"][0] + 15.24, 4), round(u15["3"][1] - 5.08, 4))
sch.wire(tp_i2c18_scl["1"][0], tp_i2c18_scl["1"][1], tp_i2c18_scl["1"][0], u15["3"][1])
sch.junction(tp_i2c18_scl["1"][0], u15["3"][1])
tp_i2c18_sda = add_tp("I2C18_SDA", round(u15["4"][0] + 15.24, 4), round(u15["4"][1] + 5.08, 4), rot=180)
sch.wire(tp_i2c18_sda["1"][0], tp_i2c18_sda["1"][1], tp_i2c18_sda["1"][0], u15["4"][1])
sch.junction(tp_i2c18_sda["1"][0], u15["4"][1])


# ===========================================================================
# BLOCK 4 (FAR-RIGHT): 4x DUAL-GATE PARALLEL 50 OHM BNC OUTPUTS (SN74LVC2G34 + 2x 82R)
# Each SN74LVC2G34 parallels 2x +/-24mA gates (+/-48mA total) through separate 82R resistors (~47R source Z;
# 18.13 mA/gate nominal at 3.3 V into 50 ohms, not a PVT limit.)
# ===========================================================================
B4_X = 711.20
sch.heading("4. HIGH-Z DAQ / 1k DS345 BNC OUTPUTS (4x SN74LVC2G34 PARALLEL + 2x 82R -> Molex 73100-0105)", 660.40, 114.30, (0, 100, 210))

BUF2G_META = dict(
    footprint="Package_TO_SOT_SMD:SOT-23-6", mpn="SN74LVC2G34DBVT",
    datasheet="https://www.ti.com/lit/ds/symlink/sn74lvc2g34.pdf",
    desc="TI dual non-inverting buffer gate (+/-24mA/ch -> +/-48mA parallel, 5.2k in stock), SOT-23-6",
)
R_82R = dict(
    footprint="Resistor_SMD:R_0603_1608Metric", mpn="RC0603FR-0782RL",
    datasheet="https://www.yageo.com/upload/media/product/productsearch/datasheet/rchip/PYu-RC_Group_51_RoHS_L_12.pdf",
    desc="82 Ohm 1% 0603 resistor (2x parallel = 41 Ohm + ~6 Ohm Rout ~= 47 Ohm 50R source term)",
)

def make_bnc_channel(y, buf_ref, res_a, res_b, bnc_ref, bnc_val, net_out, cap_ref, esd_ref, in_label=None, pd_ref=None):
    y_b = round(y + 15.24, 4)
    u_a = sch.place("74xGxx:74LVC2G34", buf_ref, "SN74LVC2G34DBVT", B4_X, y, unit=1, ref_offset=(0, -6.35, ""), val_offset=(0, -8.255, ""), **BUF2G_META)
    u_b = sch.place("74xGxx:74LVC2G34", buf_ref, "SN74LVC2G34DBVT", B4_X, y_b, unit=2, ref_offset=(0, 6.35, ""), val_offset=(0, 8.255, ""), **BUF2G_META)
    # Power unit 3 cleanly to the left of input pull-downs + 2u2 cap (zero overlap!)
    u_p = sch.place("74xGxx:74LVC2G34", buf_ref, "SN74LVC2G34DBVT", round(B4_X - 58.42, 4), round(y + 10.16, 4), unit=3, ref_offset=(-5.08, -1.27, "right"), val_offset=(-5.08, 1.27, "right"), **BUF2G_META)
    sch.power("+3V3", u_p["5"][0], round(u_p["5"][1] - 2.54, 4))
    sch.wire(u_p["5"][0], u_p["5"][1], u_p["5"][0], round(u_p["5"][1] - 2.54, 4))
    c_dec = sch.place_by_pin("Device:C", cap_ref, "2u2", "1", (round(u_p["5"][0] + 8.89, 4), u_p["5"][1]), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
    sch.wire(u_p["5"][0], u_p["5"][1], c_dec["1"][0], c_dec["1"][1])
    sch.junction(u_p["5"][0], u_p["5"][1])
    sch.gnd_on_pin(c_dec["2"], drop=0.0)
    sch.gnd_on_pin(u_p["2"], drop=0.0)

    # Tie both buffer inputs (pin 1 & pin 3) in parallel!
    in_x = round(u_a["1"][0] - 2.54, 4)
    sch.poly([u_a["1"], (in_x, y), (in_x, y_b), u_b["3"]])
    sch.junction(in_x, y)

    # Separate 82R series resistors (clean numeric designators per Review N1!)
    ra = sch.place_by_pin("Device:R", res_a, "82R", "1", (round(u_a["6"][0] + 2.54, 4), y), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_82R)
    rb = sch.place_by_pin("Device:R", res_b, "82R", "1", (round(u_b["4"][0] + 2.54, 4), y_b), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_82R)
    sch.wire(u_a["6"][0], y, ra["1"][0], y)
    sch.wire(u_b["4"][0], y_b, rb["1"][0], y_b)

    join_x = round(ra["2"][0] + 5.08, 4)
    esd_x = round(join_x + 7.62, 4)
    j_bnc = sch.place_by_pin("DrifTicks:73100-0105", bnc_ref, bnc_val, "3", (round(join_x + 25.40, 4), y), ref_offset=(0, -7.62, ""), val_offset=(0, -5.715, ""), **BNC_META)
    sch.wire(ra["2"][0], y, j_bnc["3"][0], y)
    sch.poly([rb["2"], (join_x, y_b), (join_x, y)])
    sch.junction(join_x, y)
    # Dedicated 0.25pF ESD7L5.0DT5G clamp right at BNC connector (Review M7!)
    d_esd = sch.place_by_pin("Device:D_TVS_Dual_AAC", esd_ref, "ESD7L5.0DT5G", "2", (esd_x, y), rot=90, ref_offset=(12.7, 2.54, ""), val_offset=(12.7, 4.445, ""), **ESD7L_META)
    sch.junction(esd_x, y)
    sch.gnd_on_pin(d_esd["1"], drop=0.0)
    sch.no_connect(*d_esd["3"])
    sch.label(net_out, round(join_x + 1.27, 4), y, justify="left bottom")
    sch.gnd_on_pin(j_bnc["1"], drop=0.0)

    if in_label and pd_ref:
        sch.wire(round(in_x - 15.24, 4), y, in_x, y)
        sch.label(in_label, round(in_x - 15.24, 4), y, justify="left bottom")
        r_pd = sch.place_by_pin("Device:R", pd_ref, "100k", "1", (round(in_x - 5.08, 4), y), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_100K)
        sch.junction(round(in_x - 5.08, 4), y)
        sch.gnd_on_pin(r_pd["2"], drop=0.0)
    return (u_a, in_x)

u10, u10_inx = make_bnc_channel(144.78, "U10", "R22", "R60", "J3", "BNC_10MHz", "BNC_10MHz", "C22", "D12")
sch.poly([(round(243.84 + B3_DX, 4), CLK10_Y), (round(243.84 + B3_DX, 4), round(21.59 + B3_DY, 4)), (round(u10_inx - 5.08, 4), round(21.59 + B3_DY, 4)), (round(u10_inx - 5.08, 4), u10["1"][1]), (u10_inx, u10["1"][1])])
sch.junction(round(243.84 + B3_DX, 4), CLK10_Y)
make_bnc_channel(200.66, "U11", "R23", "R61", "J4", "BNC_SAMP", "BNC_SAMP", "C23", "D13", in_label="SAMP_CLK_IN", pd_ref="R24")
make_bnc_channel(256.54, "U12", "R25", "R62", "J5", "BNC_1PPS", "BNC_1PPS", "C24", "D14", in_label="LOCAL_1PPS_IN", pd_ref="R26")
make_bnc_channel(312.42, "U20", "R52", "R63", "J11", "BNC_TRIG", "BNC_TRIG", "C37", "D15", in_label="TRIG_OUT_IN", pd_ref="R53")


# ===========================================================================
# BLOCK 5 (MID-RIGHT): CAN-FD — 3 DIRECT WIRES FROM STM32 (PB9/PB8/PB4)!
# ===========================================================================
CAN_Y = 307.34
sch.heading("5. CAN-FD INTERFACE (TCAN1472VDDFRQ1 + SINGLE JST XH + 120R/JP1 + NUP2105L — DIRECT-WIRED)", 381.00, 274.32, (195, 85, 0))

u16 = sch.place(
    "DrifTicks:TCAN1472VDDFRQ1", "U16", "TCAN1472VDDFRQ1", 436.88, CAN_Y,
    footprint="Package_TO_SOT_SMD:SOT-23-8", mpn="TCAN1472VDDFRQ1",
    datasheet="https://www.ti.com/lit/ds/symlink/tcan1472-q1.pdf",
    desc="Automotive 8Mbps CAN-FD transceiver with 3.3V VIO, SOT-23-8 (IMU reuse)",
    ref_offset=(0, 15.875, ""), val_offset=(0, 17.78, ""),
)
sch.wire(u16["5"][0], u16["5"][1], u16["5"][0], round(CAN_Y - 17.78, 4))
sch.power("+3V3", u16["5"][0], round(CAN_Y - 17.78, 4))
c30 = sch.place_by_pin("Device:C", "C30", "2u2", "1", (round(u16["5"][0] - 12.70, 4), round(CAN_Y - 15.24, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **CAP_2U2)
sch.junction(u16["5"][0], round(CAN_Y - 15.24, 4))
sch.wire(u16["5"][0], round(CAN_Y - 15.24, 4), c30["1"][0], c30["1"][1])
sch.gnd_on_pin(c30["2"], drop=0.0)

sch.wire(u16["3"][0], u16["3"][1], u16["3"][0], round(CAN_Y - 17.78, 4))
sch.power("+5V", u16["3"][0], round(CAN_Y - 17.78, 4))
c31 = sch.place_by_pin("Device:C", "C31", "2u2", "1", (round(u16["3"][0] + 12.70, 4), round(CAN_Y - 15.24, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(u16["3"][0], round(CAN_Y - 15.24, 4))
sch.wire(u16["3"][0], round(CAN_Y - 15.24, 4), c31["1"][0], c31["1"][1])
sch.gnd_on_pin(c31["2"], drop=0.0)
sch.gnd_on_pin(u16["2"], drop=0.0)

# DIRECT 3-LANE MONOTONE CHANNEL FROM U5 (PB9/PB8/PB4) -> U16 (TXD/RXD/STB) + TPs!
sch.route_channel([
    (u5["62"], u16["1"], "CAN_TX",  "dst"),
    (u5["61"], u16["4"], "CAN_RX",  "dst"),
    (u5["56"], u16["8"], "CAN_STB", "dst"),
], channel_x_start=365.76, pitch=2.54, direction=-1)

r33 = sch.place_by_pin("Device:R", "R33", "10k", "2", (round(u16["1"][0] - 12.70, 4), u16["1"][1]), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_10K)
sch.junction(r33["2"][0], u16["1"][1])
sch.power("+3V3", r33["1"][0], r33["1"][1])
tp_cantx = add_tp("CAN_TX", round(u16["1"][0] - 25.40, 4), round(u16["1"][1] - 7.62, 4), rot=0)
sch.wire(tp_cantx["1"][0], tp_cantx["1"][1], tp_cantx["1"][0], u16["1"][1])
sch.junction(tp_cantx["1"][0], u16["1"][1])

r31 = sch.place_by_pin("Device:R", "R31", "10k", "1", (round(u16["8"][0] - 12.70, 4), u16["8"][1]), rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_10K)
sch.junction(r31["1"][0], u16["8"][1])
sch.gnd_on_pin(r31["2"], drop=0.0)

tp_canrx = add_tp("CAN_RX", round(u16["4"][0] - 25.40, 4), round(u16["8"][1] + 10.16, 4), rot=180)
sch.wire(tp_canrx["1"][0], tp_canrx["1"][1], tp_canrx["1"][0], u16["4"][1])
sch.junction(tp_canrx["1"][0], u16["4"][1])

CAN_P_Y, CAN_N_Y = u16["7"][1], u16["6"][1]
CAN_TOP_Y, CAN_BOT_Y = round(CAN_Y - 17.78, 4), round(CAN_Y + 12.70, 4)
X_B1, X_TERM, X_ESD = 485.14, 530.86, 558.80
j8 = sch.place("Connector_Generic:Conn_01x04", "J8", "CAN_JST", 505.46, CAN_N_Y, mirror="x", ref_offset=(4.445, -1.27, "left"), val_offset=(4.445, 1.27, "left"), **JST_XH_META)
sch.wire(j8["4"][0], j8["4"][1], round(j8["4"][0] - 10.16, 4), j8["4"][1])
sch.label("VBUS_CAN", round(j8["4"][0] - 10.16, 4), j8["4"][1], justify="left bottom")
sch.wire(j8["1"][0], j8["1"][1], round(j8["1"][0] - 2.54, 4), j8["1"][1])
sch.gnd_on_pin((round(j8["1"][0] - 2.54, 4), j8["1"][1]), drop=2.54)
sch.wire(u16["7"][0], CAN_P_Y, j8["3"][0], CAN_P_Y)
sch.wire(u16["6"][0], CAN_N_Y, j8["2"][0], CAN_N_Y)
sch.label("CAN_P", round(u16["7"][0] + 2.54, 4), CAN_P_Y, justify="left bottom")
sch.label("CAN_N", round(u16["6"][0] + 2.54, 4), CAN_N_Y, justify="left bottom")
sch.poly([(X_B1, CAN_P_Y), (X_B1, CAN_TOP_Y), (X_ESD, CAN_TOP_Y)]); sch.junction(X_B1, CAN_P_Y)
sch.poly([(X_B1, CAN_N_Y), (X_B1, CAN_BOT_Y), (X_ESD, CAN_BOT_Y)]); sch.junction(X_B1, CAN_N_Y)

r32 = sch.place_by_pin("Device:R", "R32", "120R", "1", (X_TERM, round(CAN_TOP_Y + 2.54, 4)), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_120R)
sch.wire(X_TERM, CAN_TOP_Y, r32["1"][0], r32["1"][1]); sch.junction(X_TERM, CAN_TOP_Y)
jp1 = sch.place_by_pin(
    "Jumper:Jumper_2_Open", "JP1", "TERM_120R", "2", (X_TERM, round(r32["2"][1] + 2.54, 4)), rot=90,
    footprint="Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm", mpn="SOLDER_JUMPER_2P",
    datasheet="https://www.kicad.org/", desc="2-pin open solder jumper for optional 120 Ohm CAN-FD bus termination",
    ref_offset=(5.08, -1.27, ""), val_offset=(6.35, 1.27, ""),
)
sch.wire(r32["2"][0], r32["2"][1], jp1["2"][0], jp1["2"][1])
sch.wire(jp1["1"][0], jp1["1"][1], X_TERM, CAN_BOT_Y); sch.junction(X_TERM, CAN_BOT_Y)

d5 = sch.place("Power_Protection:NUP2105L", "D5", "NUP2105LT1G", round(X_ESD + 7.62, 4), CAN_N_Y, rot=90,
    footprint="Package_TO_SOT_SMD:SOT-23", mpn="NUP2105LT1G",
    datasheet="https://www.onsemi.com/pdf/datasheet/nup2105l-d.pdf",
    desc="Dual bidirectional CAN/CAN-FD ESD TVS diode, SOT-23", ref_offset=(0, -8.89, ""), val_offset=(0, -6.985, ""))
sch.poly([(X_ESD, CAN_TOP_Y), (X_ESD, d5["2"][1]), d5["2"]])
sch.poly([(X_ESD, CAN_BOT_Y), (X_ESD, d5["1"][1]), d5["1"]])
sch.wire(d5["3"][0], d5["3"][1], round(d5["3"][0] + 2.54, 4), d5["3"][1])
sch.gnd_on_pin((round(d5["3"][0] + 2.54, 4), d5["3"][1]), drop=2.54)

tp_canp = add_tp("CAN_P", 505.46, round(CAN_TOP_Y - 5.08, 4))
sch.wire(tp_canp["1"][0], tp_canp["1"][1], tp_canp["1"][0], CAN_TOP_Y); sch.junction(tp_canp["1"][0], CAN_TOP_Y)
tp_cann = add_tp("CAN_N", 505.46, round(CAN_BOT_Y + 5.08, 4), rot=180)
sch.wire(tp_cann["1"][0], tp_cann["1"][1], tp_cann["1"][0], CAN_BOT_Y); sch.junction(tp_cann["1"][0], CAN_BOT_Y)


# ===========================================================================
# BLOCK 6B (LOWER-RIGHT): 4x 3mm THT STATUS LEDs — 4 DIRECT WIRES FROM STM32!
# ===========================================================================
sch.heading("6B. MCU STATUS LEDs (4x 3mm THT + 330R — DIRECT-WIRED FROM STM32 PC7/PC8/PC9/PC12)", 381.00, 355.60, (40, 120, 60))

LED_THT_SPECS = [
    ("38", "D6", "R37", "LED_1_RED", "WP710A10ID", "https://www.mouser.com/datasheet/3/308/1/WP710A10ID.pdf", "Kingbright 3mm THT Red status LED"),
    ("39", "D7", "R38", "LED_2_GRN", "WP710A10GD", "https://www.mouser.com/datasheet/3/308/1/WP710A10GD.pdf", "Kingbright 3mm THT Green status LED"),
    ("40", "D8", "R39", "LED_3_YEL", "WP710A10YD", "https://www.mouser.com/datasheet/3/308/1/WP710A10YD.pdf", "Kingbright 3mm THT Yellow status LED"),
    ("53", "D9", "R40", "LED_4_RED", "WP710A10ID", "https://www.mouser.com/datasheet/3/308/1/WP710A10ID.pdf", "Kingbright 3mm THT Red status LED"),
]
for idx, (u5_p, dref, rref, net_nm, mpn, ds, desc) in enumerate(LED_THT_SPECS):
    lx = round(406.40 + idx * 25.40, 4)
    ly = 383.54
    r_led = sch.place_by_pin("Device:R", rref, "330R", "1", (lx, ly), rot=0, ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **R_330R)
    d_led = sch.place_by_pin(
        "Device:LED", dref, net_nm, "2", r_led["2"], rot=90,
        footprint="LED_THT:LED_D3.0mm", mpn=mpn, datasheet=ds, desc=desc,
        ref_offset=(5.08, -1.27, ""), val_offset=(6.985, 1.27, ""),
    )
    sch.gnd_on_pin(d_led["1"], drop=0.0)
    bus_x = round(353.06 - idx * 2.54, 4)
    bus_y = round(378.46 - idx * 2.54, 4)
    sch.poly([u5[u5_p], (bus_x, u5[u5_p][1]), (bus_x, bus_y), (lx, bus_y), r_led["1"]])
    sch.label(net_nm, round(u5[u5_p][0] + 2.54, 4), u5[u5_p][1], justify="left bottom")
    tp_l = add_tp(net_nm[:5], lx, round(365.76, 4))
    sch.wire(tp_l["1"][0], tp_l["1"][1], lx, bus_y)
    sch.junction(lx, bus_y)


# ===========================================================================
# BLOCK 6 (LOWER-LEFT): GNSS RECEIVER (MAX-M10M-20B) — 5 DIRECT WIRES INTO STM32!
# ===========================================================================
DX, DY = 0.0, 297.18
sch.heading("6. GNSS RECEIVER (u-blox MAX-M10M-20B) & 3-PIN ACTIVE ANTENNA SUPERVISOR — DIRECT-WIRED INTO STM32", 25.40, 317.50, (25, 120, 65))

U1_X, U1_Y = round(198.12 + DX, 4), round(71.12 + DY, 4)
u1 = sch.place(
    "DrifTicks:MAX-M10M-20B", "U1", "MAX-M10M-20B", U1_X, U1_Y,
    footprint="DrifTicks:MAXM10M20B", mpn="MAX-M10M-20B",
    datasheet="https://www.mouser.com/datasheet/3/3699/1/MAX_M10M_20B_DataSheet_UBXDOC_963802114_13063.pdf",
    desc="u-blox M10 GNSS module, integrated LNA+SAW, 3V3 VCC/V_IO",
    ref_offset=(0, -3.81, ""), val_offset=(0, -0.635, ""),
)
RF_Y, LNA_Y = u1["11"][1], u1["13"][1]
sch.no_connect(*u1["14"]); sch.no_connect(*u1["6"]); sch.no_connect(*u1["18"]); sch.no_connect(*u1["15"])

RAIL_Y = round(38.10 + DY, 4)
sch.wire(u1["8"][0], u1["8"][1], u1["8"][0], RAIL_Y)
sch.wire(u1["7"][0], u1["7"][1], u1["7"][0], RAIL_Y)
sch.wire(round(180.34 + DX, 4), RAIL_Y, u1["7"][0], RAIL_Y)
sch.junction(u1["8"][0], RAIL_Y); sch.junction(u1["7"][0], RAIL_Y)
sch.power("+3V3", u1["7"][0], round(33.02 + DY, 4))
sch.wire(u1["7"][0], round(33.02 + DY, 4), u1["7"][0], RAIL_Y)
sch.pack_decoupling_bank([("C3", "2u2", CAP_2U2), ("C4", "2u2", CAP_2U2)], RAIL_Y, round(180.34 + DX, 4), pitch=6.35)
sch.junction(round(180.34 + DX, 4), RAIL_Y)
sch.junction(round(186.69 + DX, 4), RAIL_Y)
sch.gnd_on_pin(u1["1"], drop=0.0)

r57 = sch.place_by_pin("Device:R", "R57", "0R", "1", (round(u1["4"][0] + 7.62, 4), u1["4"][1]), rot=90, ref_offset=(0, -2.54, ""), val_offset=(0, 2.54, ""), **R_0R)
sch.wire(u1["4"][0], u1["4"][1], r57["1"][0], u1["4"][1])

sch.route_channel([
    (u1["2"],   u5["52"], "GNSS_TXD",     "src"),
    (u1["3"],   u5["51"], "GNSS_RXD",     "src"),
    (r57["2"],  u5["29"], "GNSS_1PPS",    "src"),
    (u1["5"],   u5["27"], "GNSS_EXTINT",  "src"),
    (u1["9"],   u5["26"], "GNSS_RESET_N", "src"),
], channel_x_start=254.00, pitch=2.54, direction=1)

for tp_nm, tap_x, tap_y, tpy, rot in [
    ("GNSS_TXD",  236.22, u1["2"][1], round(u1["2"][1] - 10.16, 4), 0),
    ("GNSS_RXD",  246.38, u1["3"][1], round(u1["2"][1] - 10.16, 4), 0),
    ("GNSS_1PPS", 246.38, u1["4"][1], round(u1["9"][1] + 15.24, 4), 180),
    ("EXTINT",    236.22, u1["5"][1], round(u1["9"][1] + 15.24, 4), 180),
    ("RESET_N",   226.06, u1["9"][1], round(u1["9"][1] + 15.24, 4), 180),
]:
    add_tp(tp_nm, tap_x, tpy, rot=rot)
    sch.wire(tap_x, tap_y, tap_x, tpy)
    sch.junction(tap_x, tap_y)

ANT_Y = round(53.34 + DY, 4)
BIAS_X = round(91.44 + DX, 4)
j1 = sch.place(
    "Connector:Conn_Coaxial", "J1", "SMA_ANT", round(40.64 + DX, 4), ANT_Y, mirror="y",
    footprint="Connector_Coaxial:SMA_Molex_73251-1153_EdgeMount_Horizontal", mpn="73251-1153",
    datasheet="https://www.molex.com/en-us/products/part-detail/732511153",
    desc="50 Ohm SMA female edge-mount RF connector",
    ref_offset=(-2.54, -4.445, ""), val_offset=(-2.54, -2.54, ""),
)
sch.gnd_on_pin(j1["2"], drop=0.0)

d1 = sch.place_by_pin(
    "Device:D_TVS_Dual_AAC", "D1", "ESD7L5.0DT5G", "2", (round(50.80 + DX, 4), ANT_Y), rot=90,
    footprint="Package_TO_SOT_SMD:SOT-723", mpn="ESD7L5.0DT5G",
    datasheet="https://www.onsemi.com/pdf/datasheet/esd7l5.0d-d.pdf",
    desc="0.25pF (series pin1-2) 5V 10.4V-clamp silicon RF ESD TVS diode, SOT-723",
    ref_offset=(8.89, -1.905, ""), val_offset=(8.89, 0.635, ""),
)
sch.junction(round(50.80 + DX, 4), ANT_Y)
sch.gnd_on_pin(d1["1"], drop=0.0)
sch.no_connect(*d1["3"])

c1 = sch.place_by_pin("Device:C", "C1", "47p", "2", (round(160.02 + DX, 4), RF_Y), rot=90, ref_offset=(0, -5.715, ""), val_offset=(0, -3.81, ""), **CAP_47P)
sch.poly([j1["1"], (round(134.62 + DX, 4), ANT_Y), (round(134.62 + DX, 4), RF_Y), c1["1"]])
sch.label("RF_ANT_50R", round(137.16 + DX, 4), RF_Y, justify="left bottom")
sch.wire(c1["2"][0], RF_Y, u1["11"][0], RF_Y)
sch.label("RF_IN_50R", round(162.56 + DX, 4), RF_Y, justify="left bottom")

l1 = sch.place_by_pin(
    "Device:L", "L1", "27nH", "1", (BIAS_X, ANT_Y),
    footprint="Inductor_SMD:L_0603_1608Metric", mpn="LQW18AN27NJ00D",
    datasheet="https://www.mouser.com/datasheet/3/76/2/JELF243A_0024.pdf",
    desc="27nH 5% 500mA 0603 wirewound RF Bias-T inductor (IM L3)",
    ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"),
)
sch.junction(BIAS_X, ANT_Y)

r1 = sch.place_by_pin("Device:R", "R1", "10R", "1", l1["2"], rot=0, ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_10R)
SENSE_Y, SW_Y = l1["2"][1], r1["2"][1]
sch.junction(BIAS_X, SENSE_Y)

c2 = sch.place_by_pin("Device:C", "C2", "10n", "1", (round(107.95 + DX, 4), SENSE_Y), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_10N)
sch.wire(BIAS_X, SENSE_Y, c2["1"][0], SENSE_Y)
sch.gnd_on_pin(c2["2"], drop=0.0)

u4 = sch.place(
    "Power_Management:MIC2091-1YM5", "U4", "MIC2091-1YM5", round(127.00 + DX, 4), round(76.20 + DY, 4), mirror="y",
    footprint="Package_TO_SOT_SMD:SOT-23-5", mpn="MIC2091-1YM5-TR",
    datasheet="https://www.mouser.com/datasheet/3/282/1/MIC2090_1_Current_Limiting_Power_Distribution_Switches_DS20006611A.pdf",
    desc="100mA hardware current-limiting high-side antenna switch, SOT-23-5",
    ref_offset=(0, -8.255, ""), val_offset=(0, -6.35, ""),
)
sch.gnd_on_pin(u4["2"], drop=0.0)
# R59: horizontal 10k pull-up on U4.4 (MIC2091 open-drain FAULT output — cleanly below C8!)
r59 = sch.place_by_pin("Device:R", "R59", "10k", "1", (round(u4["4"][0] + 2.54, 4), round(u4["4"][1] + 13.97, 4)), rot=90, ref_offset=(5.08, 2.54, ""), val_offset=(5.08, 4.445, ""), **R_10K)
sch.poly([u4["4"], (r59["1"][0], u4["4"][1]), r59["1"]])
fault_supply = (round(r59["2"][0]+13.97,4),round(r59["2"][1]+7.62,4))
fault_elbow = round(r59["2"][0]+5.08,4)
sch.poly([r59["2"],(fault_elbow,r59["2"][1]),(fault_elbow,fault_supply[1]),fault_supply])
sch.power("+3V3", *fault_supply)
sch.label("ANT_FAULT_N", *r59["1"], justify="right bottom")
sch.poly([u4["5"], (BIAS_X, u4["5"][1]), (BIAS_X, SW_Y)])
sch.junction(BIAS_X, SW_Y)

c5 = sch.place_by_pin("Device:C", "C5", "2u2", "1", (round(107.95 + DX, 4), round(u4["5"][1] + 2.54, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(round(107.95 + DX, 4), u4["5"][1])
sch.wire(round(107.95 + DX, 4), u4["5"][1], c5["1"][0], c5["1"][1])
sch.gnd_on_pin(c5["2"], drop=0.0)

sch.wire(u4["1"][0], u4["1"][1], round(154.94 + DX, 4), u4["1"][1])
fb1 = sch.place_by_pin("Device:FerriteBead_Small", "FB1", "BLM18HE152SN1D", "2", (round(139.70 + DX, 4), round(u4["1"][1] - 2.54, 4)), rot=0, ref_offset=(2.54, -3.81, "left"), val_offset=(2.54, -1.905, "left"), **FB_META)
sch.junction(round(139.70 + DX, 4), u4["1"][1])
sch.wire(round(139.70 + DX, 4), u4["1"][1], fb1["2"][0], fb1["2"][1])
sch.power("+3V3", fb1["1"][0], fb1["1"][1])
sch.label("VDD_ANT_FILT", round(u4["1"][0] + 8.89, 4), u4["1"][1], justify="bottom")

c8 = sch.place_by_pin("Device:C", "C8", "2u2", "1", (round(147.32 + DX, 4), round(u4["1"][1]+5.08,4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.wire(c8["1"][0],u4["1"][1],*c8["1"])
sch.gnd_on_pin(c8["2"], drop=0.0)
sch.junction(round(147.32 + DX, 4), u4["1"][1])
sch.pwr_flag(round(154.94 + DX, 4), u4["1"][1], rot=0)

en_tap = (round(160.02 + DX, 4), u4["3"][1])
sch.poly([u4["3"], en_tap, (en_tap[0], LNA_Y), u1["13"]])
en_pd = sch.place_by_pin("Device:R", "R67", "100k", "1", en_tap, ref_offset=(-2.54,6.35,"right"),val_offset=(-2.54,8.255,"right"), **R_100K)
sch.junction(*en_tap)
sch.gnd_on_pin(en_pd["2"])
sch.label("ANT_OFF_N", round(162.56 + DX, 4), LNA_Y, justify="left bottom")

DIV_X = round(78.74 + DX, 4)
r3 = sch.place_by_pin("Device:R", "R3", "560R", "1", (DIV_X, round(82.55 + DY, 4)), ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_560R)
r4 = sch.place_by_pin("Device:R", "R4", "100k", "1", r3["2"], ref_offset=(-2.54, -1.27, "right"), val_offset=(-2.54, 1.27, "right"), **R_100K)
sch.poly([(BIAS_X, SW_Y), (DIV_X, SW_Y), r3["1"]])
sch.label("V_ANT_SW", round(DIV_X + 1.27, 4), SW_Y, justify="left bottom")
sch.gnd_on_pin(r4["2"], drop=0.0)

# Place TP on V_ANT_SW cleanly BELOW the horizontal wire in wide-open space between R3 and C5!
tp_vantsw = add_tp("V_ANT_SW", round(DIV_X + 5.08, 4), round(SW_Y + 5.08, 4), rot=180)
sch.wire(tp_vantsw["1"][0], tp_vantsw["1"][1], tp_vantsw["1"][0], SW_Y)
sch.junction(tp_vantsw["1"][0], SW_Y)

u2 = sch.place_by_pin(
    "Comparator:TLV7031DBV", "U2", "TS3021AILT", "3", (round(105.41 + DX, 4), round(102.87 + DY, 4)),
    footprint="Package_TO_SOT_SMD:SOT-23-5", mpn="TS3021AILT",
    datasheet="https://www.st.com/resource/en/datasheet/ts3021.pdf",
    desc="Dedicated RRIO comparator, 1.8-5V, +/-2mV max Vos, 40ns, SOT-23-5",
    ref_offset=(5.08, 3.175, "left"), val_offset=(5.08, 5.715, "left"),
)
sch.junction(DIV_X, r3["2"][1])
sch.poly([(DIV_X, r3["2"][1]), (round(88.90 + DX, 4), r3["2"][1]), (round(88.90 + DX, 4), u2["3"][1]), u2["3"]])
sch.label("V_ANT_REF", round(90.17 + DX, 4), u2["3"][1], justify="left bottom")

sch.wire(u2["5"][0], u2["5"][1], u2["5"][0], round(91.44 + DY, 4))
sch.power("+3V3", u2["5"][0], round(91.44 + DY, 4))
c6 = sch.place_by_pin("Device:C", "C6", "2u2", "1", (round(121.92 + DX, 4), round(93.98 + DY, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(u2["5"][0], round(93.98 + DY, 4))
sch.wire(u2["5"][0], round(93.98 + DY, 4), c6["1"][0], c6["1"][1])
sch.gnd_on_pin(c6["2"], drop=0.0)
sch.gnd_on_pin(u2["2"], drop=0.0)

u3a = sch.place_by_pin("74xGxx:74LVC2G07", "U3", "NC7WZ07P6X", "1", (round(127.00 + DX, 4), u2["1"][1]), unit=1, footprint="Package_TO_SOT_SMD:SOT-363_SC-70-6", mpn="NC7WZ07P6X", datasheet="https://www.onsemi.com/pdf/datasheet/nc7wz07-d.pdf", desc="Dual open-drain buffer SC-70-6", ref_offset=(-3.81, -6.985, "left"), val_offset=(-3.81, -5.08, "left"))
sch.wire(u2["1"][0], u2["1"][1], u3a["1"][0], u3a["1"][1])
u3b = sch.place_by_pin("74xGxx:74LVC2G07", "U3", "NC7WZ07P6X", "3", (round(127.00 + DX, 4), round(u2["1"][1] + 15.24, 4)), unit=2, footprint="Package_TO_SOT_SMD:SOT-363_SC-70-6", mpn="NC7WZ07P6X", datasheet="https://www.onsemi.com/pdf/datasheet/nc7wz07-d.pdf", desc="Dual open-drain buffer SC-70-6", ref_offset=(-3.81, -6.985, "left"), val_offset=(-3.81, -5.08, "left"))

SENSE_X = round(68.58 + DX, 4)
sch.poly([(BIAS_X, SENSE_Y), (SENSE_X, SENSE_Y), (SENSE_X, u3b["3"][1]), u3b["3"]])
sch.label("V_ANT_SENSE", round(SENSE_X + 1.27, 4), SENSE_Y, justify="left bottom")
sch.junction(SENSE_X, u2["4"][1])
sch.wire(SENSE_X, u2["4"][1], u2["4"][0], u2["4"][1])

sch.route_channel([(u3a["6"], u1["16"], "ANT_DETECT", "src"), (u3b["4"], u1["17"], "ANT_SHORT_N", "src")], channel_x_start=round(170.18 + DX, 4), pitch=2.54, direction=1)

u3c = sch.place("74xGxx:74LVC2G07", "U3", "NC7WZ07P6X", round(180.34 + DX, 4), round(115.57 + DY, 4), unit=3, footprint="Package_TO_SOT_SMD:SOT-363_SC-70-6", mpn="NC7WZ07P6X", datasheet="https://www.onsemi.com/pdf/datasheet/nc7wz07-d.pdf", desc="Dual open-drain buffer SC-70-6", ref_offset=(6.35, -1.27, "left"), val_offset=(6.35, 1.27, "left"))
sch.wire(u3c["5"][0], u3c["5"][1], round(180.34 + DX, 4), round(102.87 + DY, 4))
sch.power("+3V3", round(180.34 + DX, 4), round(102.87 + DY, 4))
sch.gnd_on_pin(u3c["2"], drop=0.0)

c7 = sch.place_by_pin("Device:C", "C7", "2u2", "1", (round(200.66 + DX, 4), round(110.49 + DY, 4)), ref_offset=(2.54, -1.27, "left"), val_offset=(2.54, 1.27, "left"), **CAP_2U2)
sch.junction(round(180.34 + DX, 4), round(105.41 + DY, 4))
sch.poly([(round(180.34 + DX, 4), round(105.41 + DY, 4)), (round(200.66 + DX, 4), round(105.41 + DY, 4)), c7["1"]])
sch.gnd_on_pin(c7["2"], drop=0.0)


# ===========================================================================

# ===========================================================================
# BLOCK 7 (BOTTOM STRIP): 4x GROUNDED M3 MOUNTING HOLES + 1:1 GND TEST POINTS
# ===========================================================================
sch.heading("7. MECHANICAL (4x M3 GROUNDED MOUNTING HOLES) & MATCHED 1:1 GND TEST POINTS (2.0 mm PADS)", 25.40, 469.90, (40, 40, 40))

for idx in range(4):
    hx = round(33.02 + idx * 12.70, 4)
    hy = 482.60
    h = sch.place("Mechanical:MountingHole_Pad", f"H{idx+1}", "M3_GND", hx, hy, ref_offset=(0, -5.08, ""), val_offset=(0, -6.985, ""), **MH_META)
    sch.gnd_on_pin(h["1"], drop=0.0)

gnd_tp_start_x = 96.52
gnd_tp_y = 482.60
gnd_tp_pitch = 10.16
for k in range(sig_tp_counter):
    gx = round(gnd_tp_start_x + k * gnd_tp_pitch, 4)
    tp_ref = f"TP{sig_tp_counter + k + 1}"
    gtp = sch.place("Connector:TestPoint", tp_ref, "GND", gx, gnd_tp_y, rot=0, ref_offset=(0, -5.08, ""), val_offset=(0, -6.985, ""), **TP_META)
    sch.wire(gtp["1"][0], gtp["1"][1], gtp["1"][0], round(gnd_tp_y + 5.08, 4))
    if k == 0:
        first_gx = gtp["1"][0]
    last_gx = gtp["1"][0]
    if 0 < k < sig_tp_counter - 1:
        sch.junction(gtp["1"][0], round(gnd_tp_y + 5.08, 4))
sch.wire(first_gx, round(gnd_tp_y + 5.08, 4), last_gx, round(gnd_tp_y + 5.08, 4))
sch.gnd_on_pin((first_gx, round(gnd_tp_y + 5.08, 4)), drop=0.0)
sch.junction(first_gx, round(gnd_tp_y + 5.08, 4))

for title, x, lines in [
    ("POWER AND ASSEMBLY",25.40,[
        "J6 laptop / J8 protected 5 V CAN. No input OV cutoff before OR.",
        "USB: verify laptop port budget. Rd alone does not negotiate current.",
        "U22 after OR: 1 A nominal total, 5.50 V OVLO. C41 sets slew.",
        "Check hot plug, rail drop, reverse current and faults before release.",
        "R54/55/56 DNP. Remove R12 before fitting R56 (MCU DAC).",
        "J7: target sense only. Mark pin 1 on assembly. C9 is input bulk."]),
    ("STARTUP AND CLOCKS",285.75,[
        "Boot HSI. Hold PC0 low. Wait for 1V8 and U15 bias (20 ms RC),",
        "then check I2C ACKs. DAC: REF-DIV=1, BUFF-GAIN=1, check REF-ALARM.",
        "U6 volatile setup: LVCMOS input, 25/50/50 MHz. No EEPROM writes.",
        "Verify clocks before HSE bypass and system clock change.",
        "Release PHY after stable REF_CLK and >=25 ms valid power.",
        "Check PHY mode 111. MCU RMII inputs must be high-Z during reset."]),
    ("INTERFACES AND BRING-UP",550.00,[
        "BNC outputs: high-Z DAQ or 1k DS345 (>1 Vpp). Common earth.",
        "50 ohm test: 18.13 mA/gate ideal at 3.3 V. Verify 18.5 mA limit.",
        "Fit JP1 at CAN endpoints only. Check +5V >=4.5 V at U16.",
        "U1: configure 3-pin supervision, shutdown and retry after reset.",
        "Scope EN, FAULT and R1 current for open, normal and short tests.",
        "RF 50 ohm / USB 90 ohm diff / Ethernet 100 ohm diff / CAN 120 ohm diff."])
]:
    sch.heading(title,x,511.81,(30,65,100))
    for j,line in enumerate(lines):
        sch.note(line,x,round(518.16+4.445*j,4),size=1.27)

sch.write(OUT_SCH)

# compact_sch uses fresh UUIDs. Keep existing component/child pin IDs for
# PCB links and retain UUIDs on unchanged graphics and wires when possible.
from collections import defaultdict, deque
import json
uuid_re = re.compile(r'\(uuid "([^"]+)"\)')
node_re = re.compile(r'^\t\((?:symbol|wire|junction|no_connect|label|text)\n.*?^\t\)',re.M|re.S)
def identity(block):
    if block.startswith("\t(symbol\n"):
        ref=re.search(r'\(property "Reference" "([^"]+)"',block)[1]
        if not ref.startswith("#"):
            return ref,re.search(r'\(unit (\d+)\)',block)[1]
    return uuid_re.sub("",block)
previous = defaultdict(deque)
for item in node_re.finditer(source.read_text(encoding="utf-8")):
    previous[identity(item[0])].append(item[0])
def keep_ids(match):
    block=match[0]
    prior=previous[identity(block)]
    if not prior:
        return block
    old=prior.popleft()
    if old.startswith("\t(symbol\n") and re.findall(r'\(pin "([^"]+)"',old)!=re.findall(r'\(pin "([^"]+)"',block):
        return uuid_re.sub(uuid_re.search(old)[0],block,count=1)
    ids=iter(uuid_re.findall(old))
    return uuid_re.sub(lambda m:'(uuid "'+next(ids,m[1])+'")',block)
candidate=node_re.sub(keep_ids,OUT_SCH.read_text(encoding="utf-8"))
OUT_SCH.write_text(candidate, encoding="utf-8",newline="\n")
def cli(*args):
    subprocess.run([KICAD_CLI,"sch",*args,str(OUT_SCH)],check=True)
cli("export","pdf","-o",str(SCRATCH/"DrifTicks-REV1_rev110.pdf"))
cli("export","netlist","-o",str(SCRATCH/"rev110.net"))
cli("erc","--severity-all","--format","json","-o",str(SCRATCH/"erc_rev110.json"))
m=audit_schematic(OUT_SCH,proj_fp_dir=PROJ_FP,allowed_lga_refs={"U1","U19","U21","Y1"})
metrics={k:v for k,v in m.items() if k not in ("nets","erc_errors","erc_warnings")}
violations=[v for page in json.loads((SCRATCH/"erc_rev110.json").read_text())["sheets"] for v in page["violations"]]
print(metrics, "ERC violations",len(violations))
if violations or any(m[k] for k in ("symbol_symbol_collisions","symbol_wire_collisions","gnd_wire_collisions","constraint_violations")):
    raise SystemExit("Check failed: inspect staging outputs")



# Compare every legacy terminal with the frozen R2 input, including stacked pins.
def terminals(path):
    data = path.read_text(encoding="utf-8").split("(nets",1)[1]
    result = {}
    for chunk in re.split(r'\(net\s+\(code ',data)[1:]:
        name = re.search(r'\(name "([^"]+)"',chunk)[1].lstrip("/")
        for ref,pin in re.findall(r'\(node\s+\(ref "([^"]+)"\)\s+\(pin "([^"]+)"',chunk):
            key = f"{ref}.{pin}"
            if key in result:
                raise ValueError(f"Duplicate terminal {key}")
            result[key] = name
    return result

expected = terminals(Path(__file__).with_name("rev100.net"))
actual = terminals(SCRATCH/"rev110.net")
removed = {"U23","D18","C44","C45","R73","R74","R75","R76","R77"}
expected = {k:v for k,v in expected.items() if k.split(".")[0] not in removed}
expected.update({"U17.1":"VBUS_USB","U18.1":"VBUS_CAN","R35.2":"OR_5V","R36.2":"OR_5V",
                 "U22.4":"OR_5V","C42.1":"OR_5V","R68.1":"OR_5V","U22.5":"+5V","D17.1":"+5V"})
if actual!=expected or len(expected)!=657:
    raise SystemExit(f"Unexpected terminal changes: {len(actual)} {sorted(actual.items() ^ expected.items())[:12]}")
print(f"Verified {len(expected)} terminals against rev100 and shared limiter changes.")

# A matching netlist alone misses collinear wires and pins on unrelated tracks.
from compact_sch import parse, children, value
import math
tree = parse(candidate)
def field(node,key,default=""):
    return next((value(row[1]) for row in children(node,key)),default)
def xy(node):
    return tuple(round(float(value(a)),4) for a in node[1:3])
def position(node):
    at = next(iter(children(node,"at")))
    return xy(at),int(float(value(at[3]))) if len(at)>3 else 0
wires = [tuple(xy(p) for p in children(next(iter(children(w,"pts"))),"xy"))
         for w in children(tree,"wire")]
issues = []
def interior(q,a,b):
    return q!=a and q!=b and min(a[0],b[0])<=q[0]<=max(a[0],b[0]) and min(a[1],b[1])<=q[1]<=max(a[1],b[1])
dots = {position(j)[0] for j in children(tree,"junction")}
from collections import Counter
ends = Counter(q for pair in wires for q in pair)
for q,count in ends.items():
    if count>=3 and q not in dots:
        issues.append(("junction missing",q))
for i,(a,b) in enumerate(wires):
    if a==b or (a[0]!=b[0] and a[1]!=b[1]):
        issues.append(("wire",a,b))
    for c,d in wires[:i]:
        if {a,b}=={c,d} or any(interior(q,a,b) for q in (c,d)) or any(interior(q,c,d) for q in (a,b)):
            issues.append(("overlap or unsplit T",a,b,c,d))
    if any(interior(q,a,b) for q in dots):
        issues.append(("unsplit junction",a,b))
libraries = {value(lib[1]):lib for lib in children(next(iter(children(tree,"lib_symbols"))),"symbol")}
power_count = 0
for sym in children(tree,"symbol"):
    lib = field(sym,"lib_id")
    (sx,sy),angle = position(sym)
    mirror = field(sym,"mirror")
    if lib.startswith("power:") and lib!="power:PWR_FLAG":
        power_count+=1
        if angle or mirror:
            issues.append(("power orientation",lib,sx,sy))
    co,si = round(math.cos(math.radians(angle))),round(math.sin(math.radians(angle)))
    for unit in children(libraries[lib],"symbol"):
        if value(unit[1]).split("_")[-2] not in ("0",str(field(sym,"unit"))):
            continue
        for pin in children(unit,"pin"):
            (px,py),_=position(pin)
            q=(round(sx+(-1 if mirror=="y" else 1)*(co*px-si*py),4),
               round(sy-(-1 if mirror=="x" else 1)*(co*py+si*px),4))
            if any(interior(q,a,b) for a,b in wires):
                issues.append(("pin inside wire",lib,field(pin,"number"),q))
if issues:
    raise SystemExit(f"Geometry failures {issues[:10]}")
print(f"Verified {power_count} upright supplies/grounds, {len(wires)} wire segments and all pin locations.")
# Use KiCad's plotted text positions, including generated fields and net labels.
import fitz
with fitz.open(SCRATCH/"DrifTicks-REV1_rev110.pdf") as pdf:
    for x0,y0,x1,y1,word,*_ in pdf[0].get_text("words"):
        left,top,right,bottom = (v*25.4/72 for v in (x0,y0,x1,y1))
        for (x,y),(xx,yy) in wires:
            if max(x,xx)>left+.13 and min(x,xx)<right-.13 and max(y,yy)>top+.13 and min(y,yy)<bottom-.13:
                issues.append((word,x,y,xx,yy))
if issues:
    raise SystemExit(f"PDF text on wire {issues[:12]}")
print("No wire centerlines inside PDF word boxes (0.13 mm edge allowance).")

