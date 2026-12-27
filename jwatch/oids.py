"""Numeric objects shared by Net-SNMP, PySNMP and Junos polling."""

UPTIME = "1.3.6.1.2.1.1.3.0"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
POE_DETECTION = "1.3.6.1.2.1.105.1.1.1.6"
POE_BUDGET = "1.3.6.1.2.1.105.1.3.1.1.2"
POE_CONSUMPTION = "1.3.6.1.2.1.105.1.3.1.1.4"
POE_STATUS = {
    1: "disabled",
    2: "searching",
    3: "deliveringPower",
    4: "fault",
    5: "test",
    6: "otherFault",
}
