#!/usr/bin/env bash
# GPUProof: turn on hardware protection (level 4) on an owner's machine.
#
#   sudo bash protect.sh                 # dry run: check everything, print what would be done (default)
#   sudo bash protect.sh --apply         # do it (asks before each step that changes the machine)
#
# What it sets up: the GPUProof agent inside a confidential VM (AMD SEV-SNP or Intel TDX), with the
# NVIDIA GPU passed in in confidential-computing mode. Then the agent attests by itself every 12 hours.
#
# STATUS: written against public AMD/Intel/NVIDIA/QEMU documentation, NOT yet tested on real confidential
# hardware. QEMU and kernel flags differ between versions; read each printed command before applying.
# The approved agent VM image (gpuproof-agent.qcow2) and its measurement are published by GPUProof.
set -uo pipefail
APPLY=0; [ "${1:-}" = "--apply" ] && APPLY=1
IMAGE="${GPUPROOF_IMAGE:-/var/lib/gpuproof/gpuproof-agent.qcow2}"
OVMF="${GPUPROOF_OVMF:-/usr/share/ovmf/OVMF.amdsev.fd}"
MEM="${GPUPROOF_VM_MEM:-32G}"
ok=0; bad=0
pass() { echo "  [ok]   $*"; ok=$((ok+1)); }
fail() { echo "  [todo] $*"; bad=$((bad+1)); }
step() { echo; echo "== $*"; }
run() {  # print, and run only with --apply after a yes
  echo "  \$ $*"
  if [ "$APPLY" = 1 ]; then read -r -p "  run this? [y/N] " a; [ "$a" = y ] && eval "$@"; fi
}

[ "$(id -u)" = 0 ] || { echo "Run as root (sudo)."; exit 1; }

step "1. CPU support"
VENDOR=$(grep -m1 vendor_id /proc/cpuinfo | awk '{print $3}'); VENDOR=${VENDOR:-"unknown (not x86)"}
TEE=""
if [ "$VENDOR" = AuthenticAMD ]; then
  [ "$(cat /sys/module/kvm_amd/parameters/sev_snp 2>/dev/null)" = Y ] && { pass "AMD SEV-SNP enabled in KVM"; TEE=snp; } \
    || fail "AMD SEV-SNP is off: enable SEV-SNP, SMEE and IOMMU in BIOS, boot a kernel with SNP host support (kvm_amd sev_snp=1)"
elif [ "$VENDOR" = GenuineIntel ]; then
  [ "$(cat /sys/module/kvm_intel/parameters/tdx 2>/dev/null)" = Y ] && { pass "Intel TDX enabled in KVM"; TEE=tdx; } \
    || fail "Intel TDX is off: enable TME/TDX in BIOS, boot a TDX host kernel (kvm_intel tdx=1)"
else
  fail "CPU vendor $VENDOR has no SEV-SNP/TDX: level 4 is not possible on this machine"
fi
[ -d /sys/kernel/iommu_groups ] && [ "$(ls /sys/kernel/iommu_groups | wc -l)" -gt 0 ] && pass "IOMMU active" \
  || fail "IOMMU is off: enable it in BIOS and add amd_iommu=on / intel_iommu=on to the kernel command line"

step "2. GPU support"
BDF=$(lspci -D -d 10de: 2>/dev/null | awk '/3D|VGA/ {print $1; exit}')
NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)
[ -n "$BDF" ] && pass "NVIDIA GPU at $BDF ${NAME:+($NAME)}" || fail "no NVIDIA GPU found"
echo "$NAME" | grep -qiE 'H100|H200|H800|H20|GH200|B100|B200|GB200|B300' && pass "GPU model supports confidential computing" \
  || fail "GPU '$NAME' has no confidential-computing mode (needs H100 or newer)"
CC=$(nvidia-smi conf-compute -f 2>/dev/null | grep -io 'on\|off' | head -1)
[ "${CC,,}" = on ] && pass "GPU confidential-computing mode is ON" || {
  fail "GPU confidential-computing mode is ${CC:-unknown}"
  [ -n "$BDF" ] && run "python3 /opt/gpu-admin-tools/nvidia_gpu_tools.py --gpu-bdf=$BDF --set-cc-mode=on --reset-after-cc-mode-switch"
}

step "3. Virtualisation tools and the GPUProof image"
command -v qemu-system-x86_64 >/dev/null && pass "QEMU: $(qemu-system-x86_64 --version | head -1)" || fail "install QEMU (with SEV-SNP/TDX support)"
[ -f "$OVMF" ] && pass "firmware $OVMF" || fail "confidential VM firmware not found at $OVMF (set GPUPROOF_OVMF)"
[ -f "$IMAGE" ] && pass "agent image $IMAGE" || fail "GPUProof agent image not found at $IMAGE (download the published image; its measurement is on GPUProof's approved list)"

step "4. Hand the GPU to the VM and start it"
if [ -n "$BDF" ]; then
  run "modprobe vfio-pci && echo $BDF > /sys/bus/pci/devices/$BDF/driver/unbind 2>/dev/null; echo vfio-pci > /sys/bus/pci/devices/$BDF/driver_override && echo $BDF > /sys/bus/pci/drivers_probe"
fi
COMMON="-enable-kvm -m $MEM -smp 8 -nographic -drive file=$IMAGE,if=virtio,format=qcow2 -netdev user,id=n0 -device virtio-net-pci,netdev=n0 ${BDF:+-device vfio-pci,host=$BDF}"
case "$TEE" in
  snp) run "qemu-system-x86_64 $COMMON -cpu EPYC-v4 -bios $OVMF \
         -machine q35,confidential-guest-support=sev0,memory-backend=ram1 \
         -object memory-backend-memfd,id=ram1,size=$MEM,share=true,prealloc=false \
         -object sev-snp-guest,id=sev0,cbitpos=51,reduced-phys-bits=1" ;;
  tdx) run "qemu-system-x86_64 $COMMON -cpu host -bios $OVMF \
         -machine q35,kernel_irqchip=split,confidential-guest-support=tdx0 -object tdx-guest,id=tdx0" ;;
  *) echo "  (skipped: CPU protection is not available yet)";;
esac

step "5. Inside the VM"
echo "  The image starts: python3 gpuproof_agent.py serve --server <GPUProof> ... ; it re-attests every 12 hours."
echo "  Check on GPUProof: My GPUs -> Verified agents should show 'Protected (L4)'."

echo; echo "Summary: $ok ready, $bad to do.$( [ "$APPLY" = 0 ] && echo ' (dry run: nothing was changed)')"
