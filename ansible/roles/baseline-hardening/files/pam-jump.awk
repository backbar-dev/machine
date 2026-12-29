# Follows pam_unix's success=N jump in /etc/pam.d/common-auth and fails
# unless a correct password reaches pam_permit (see tasks/main.yml).
$1 == "auth" { n++; line[n] = $0; if ($0 ~ /pam_unix\.so/) unix = n }
END {
  if (!unix) { print "common-auth has no pam_unix line"; exit 1 }
  jump = 0
  if (match(line[unix], /success=[0-9]+/)) jump = substr(line[unix], RSTART + 8, RLENGTH - 8) + 0
  target = line[unix + jump + 1]
  if (target !~ /pam_permit\.so/) { print "a correct password in common-auth lands on: " target; exit 1 }
}
