#!/usr/bin/env bash
# Download the benchmark: Cisco's questions, logs and grader, and Splunk's logs. About 10 GB of downloads.
# Running it again skips what is already there.
set -euo pipefail
mkdir -p "$(dirname "$0")/data" && cd "$(dirname "$0")/data"

SEC_ACE_COMMIT=42492585352c91c528fed11d6b99a0b3e963ed29
SEC_ACE_DATA=https://huggingface.co/datasets/fdtn-ai/Sec-ACE-release-dataset/resolve/main/source/release_full.tar.zst
SEC_ACE_SHA256=2eae6805bf6dd4986e35eac6499bef6dbcf2e6a7d235e54d564ff30252426d96
BOTS=https://botsdataset.s3.amazonaws.com

echo "1/3 Cisco's code, for the grader"
[ -d sec-ace ] || git clone -q https://github.com/cisco-foundation-ai/Sec-ACE.git sec-ace
git -C sec-ace checkout -q "$SEC_ACE_COMMIT"

echo "2/3 Cisco's questions and logs (6 GB, only the defense part is kept)"
if [ ! -d defense ]; then
    curl -fL -C - -o release.tar.zst "$SEC_ACE_DATA"
    echo "$SEC_ACE_SHA256  release.tar.zst" | sha256sum -c -
    mkdir -p defense.part
    tar --use-compress-program=unzstd -xf release.tar.zst -C defense.part ./defense
    mv defense.part/defense defense && rmdir defense.part && rm release.tar.zst
fi

echo "3/3 Splunk's Boss of the SOC logs (4 GB)"
for file in botsv1/botsv1-attack-only botsv2/botsv2_data_set_attack_only botsv3/botsv3_data_set; do
    version=${file%%/*}
    [ -d "splunk/$version" ] && continue
    mkdir -p "splunk/$version.part"
    curl -fL "$BOTS/$file.tgz" | tar -xz -C "splunk/$version.part"
    mv "splunk/$version.part" "splunk/$version"
done
echo "Done."
