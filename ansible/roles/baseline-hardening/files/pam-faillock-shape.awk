# Reads /etc/pam.d/common-auth and common-account and fails unless pam_faillock
# appears exactly as the two profiles in tasks/main.yml write it, which is also
# the form the CIS checks look for: one "requisite ... preauth" line before the
# only pam_unix line, one "[default=die] ... authfail" line after it, one
# "required" line in the account stack, and no parameters on any of them
# (they live in faillock.conf). The role regenerates the stack when this fails.
FNR == 1 { file = FILENAME }
/^[[:space:]]*#/ || NF == 0 { next }
file ~ /common-auth$/ && $1 == "auth" {
  n++
  if ($0 ~ /pam_unix\.so/) { unixes++; unix = n }
  if ($0 ~ /pam_faillock\.so/) {
    faillocks++
    if (NF == 4 && $2 == "requisite" && $3 == "pam_faillock.so" && $4 == "preauth") pre = n
    if (NF == 4 && $2 == "[default=die]" && $3 == "pam_faillock.so" && $4 == "authfail") fail = n
  }
}
file ~ /common-account$/ && $1 == "account" && $0 ~ /pam_faillock\.so/ {
  accounts++
  if (NF == 3 && $2 == "required" && $3 == "pam_faillock.so") account = 1
}
END {
  if (unixes != 1) { print "common-auth has " unixes + 0 " pam_unix lines"; exit 1 }
  if (faillocks != 2 || !pre || !fail || !(pre < unix && unix < fail)) { print "common-auth does not have the two pam_faillock lines around pam_unix"; exit 1 }
  if (accounts != 1 || !account) { print "common-account does not have exactly one plain pam_faillock line"; exit 1 }
}
