Certificates of the plugins a release ships, written by `task certify-all OUT=ctl/src/mas/ctl/certificates` before the
package is built. `mas-ctl verify` and `mas-ctl plugin certificates` read them next to the ones kept in the user's
cache; a certificate here counts only while the installed plugin code still hashes to what it holds.
