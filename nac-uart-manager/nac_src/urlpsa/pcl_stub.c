/* Link-time stand-in for the NAC's libpersistence_client_library.so.7: only
 * the names nac-urlpsa uses, so the build needs nothing from the firmware.
 * At run time the NAC's real library (same soname) is loaded instead. */
int pclInitLibrary(const char *appname, int shutdownMode) { (void)appname; (void)shutdownMode; return -1; }
int pclDeinitLibrary(void) { return -1; }
int pclKeyReadData(unsigned int ldbid, const char *resource_id, unsigned int user_no, unsigned int seat_no,
                   unsigned char *buffer, int buffer_size)
{
    (void)ldbid; (void)resource_id; (void)user_no; (void)seat_no; (void)buffer; (void)buffer_size;
    return -1;
}
