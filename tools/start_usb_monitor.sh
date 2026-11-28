#!/bin/bash
# USB Traffic Sniffer using Wireshark/tshark
# Usage: ./usb_sniff.sh [options]

set -e

# --- Config ---
OUTPUT_DIR="./usb_captures"
CAPTURE_FILE="$OUTPUT_DIR/usb_capture_$(date +%Y%m%d_%H%M%S).pcap"
DURATION=60       # seconds (0 = unlimited)
INTERFACE="usbmon0"
FILTER=""

# --- Colors ---
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

print_banner() {
  echo -e "${CYAN}"
  echo "╔══════════════════════════════════╗"
  echo "║      USB Traffic Sniffer         ║"
  echo "║   Powered by Wireshark/tshark    ║"
  echo "╚══════════════════════════════════╝"
  echo -e "${NC}"
}

check_root() {
  if [[ $EUID -ne 0 ]]; then
    echo -e "${RED}[ERROR]${NC} This script must be run as root (or with sudo)."
    exit 1
  fi
}

check_dependencies() {
  echo -e "${CYAN}[*]${NC} Checking dependencies..."

  if ! command -v tshark &>/dev/null && ! command -v wireshark &>/dev/null; then
    echo -e "${RED}[ERROR]${NC} Wireshark/tshark not found. Install with:"
    echo "        sudo apt install wireshark tshark"
    exit 1
  fi

  echo -e "${GREEN}[✓]${NC} Wireshark/tshark found."
}

load_usbmon() {
  echo -e "${CYAN}[*]${NC} Loading usbmon kernel module..."
  if ! lsmod | grep -q usbmon; then
    modprobe usbmon
    echo -e "${GREEN}[✓]${NC} usbmon loaded."
  else
    echo -e "${GREEN}[✓]${NC} usbmon already loaded."
  fi
}

list_usb_devices() {
  echo -e "\n${CYAN}[*]${NC} Connected USB devices:"
  echo -e "${YELLOW}────────────────────────────────────────${NC}"
  lsusb
  echo -e "${YELLOW}────────────────────────────────────────${NC}\n"
}

list_interfaces() {
  echo -e "${CYAN}[*]${NC} Available usbmon interfaces:"
  echo -e "${YELLOW}────────────────────────────────────────${NC}"
  ls /dev/usbmon* 2>/dev/null || echo "No usbmon interfaces found."
  echo -e "${YELLOW}────────────────────────────────────────${NC}\n"
}

select_interface() {
  echo -e "${CYAN}[?]${NC} Enter interface to capture on [default: usbmon0]: "
  read -r user_iface
  if [[ -n "$user_iface" ]]; then
    INTERFACE="$user_iface"
  fi
  echo -e "${GREEN}[✓]${NC} Using interface: $INTERFACE"
}

select_duration() {
  echo -e "${CYAN}[?]${NC} Capture duration in seconds (0 = unlimited) [default: 60]: "
  read -r user_dur
  if [[ -n "$user_dur" ]]; then
    DURATION="$user_dur"
  fi
}

select_filter() {
  echo -e "${CYAN}[?]${NC} Enter a capture filter (leave blank for none):"
  echo "     Examples: 'usb.device_address == 3'  or  'usbhid'"
  read -r user_filter
  FILTER="$user_filter"
}

start_capture() {
  mkdir -p "$OUTPUT_DIR"

  echo -e "\n${GREEN}[✓]${NC} Starting capture on ${INTERFACE}..."
  echo -e "    Output: ${CAPTURE_FILE}"
  [[ $DURATION -gt 0 ]] && echo -e "    Duration: ${DURATION}s" || echo -e "    Duration: unlimited (Ctrl+C to stop)"
  echo -e "${YELLOW}────────────────────────────────────────${NC}\n"

  # Build tshark command
  CMD="tshark -i $INTERFACE -w $CAPTURE_FILE"
  [[ $DURATION -gt 0 ]] && CMD="$CMD -a duration:$DURATION"
  [[ -n "$FILTER" ]] && CMD="$CMD -f \"$FILTER\""

  eval $CMD

  echo -e "\n${GREEN}[✓]${NC} Capture complete! Saved to: ${CAPTURE_FILE}"
}

open_in_wireshark() {
  echo -e "${CYAN}[?]${NC} Open capture in Wireshark? (y/n): "
  read -r open_ws
  if [[ "$open_ws" == "y" || "$open_ws" == "Y" ]]; then
    if command -v wireshark &>/dev/null; then
      wireshark "$CAPTURE_FILE" &
    else
      echo -e "${RED}[!]${NC} Wireshark GUI not found. Open manually: wireshark $CAPTURE_FILE"
    fi
  fi
}

usage() {
  echo "Usage: $0 [OPTIONS]"
  echo ""
  echo "Options:"
  echo "  -i INTERFACE   USB interface to capture (default: usbmon0)"
  echo "  -d DURATION    Duration in seconds (default: 60, 0=unlimited)"
  echo "  -f FILTER      Capture filter string"
  echo "  -o OUTPUT      Output file path"
  echo "  -l             List USB devices and interfaces, then exit"
  echo "  -h             Show this help"
  echo ""
  echo "Examples:"
  echo "  sudo $0 -i usbmon1 -d 30"
  echo "  sudo $0 -i usbmon0 -d 0 -f 'usbhid'"
  exit 0
}

# --- Parse args ---
while getopts "i:d:f:o:lh" opt; do
  case $opt in
    i) INTERFACE="$OPTARG" ;;
    d) DURATION="$OPTARG" ;;
    f) FILTER="$OPTARG" ;;
    o) CAPTURE_FILE="$OPTARG" ;;
    l)
      list_usb_devices
      list_interfaces
      exit 0
      ;;
    h) usage ;;
    *) usage ;;
  esac
done

# --- Main ---
print_banner
check_root
check_dependencies
load_usbmon
list_usb_devices
list_interfaces

# Interactive mode if no interface specified via args
if [[ $OPTIND -eq 1 ]]; then
  select_interface
  select_duration
  select_filter
fi

start_capture
open_in_wireshark