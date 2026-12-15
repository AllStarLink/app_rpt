# Testing

The tests in this repository use the Asterisk test suite.
The tests live in two places:

- `tests/apps/rpt` - tests for `app_rpt`
- `tests/channels` - tests for the channel drivers

Each test has a `test-config.yaml` file and its own Asterisk configuration
in a `configs/ast1` directory.

## Set up the test environment

The easy way is to use the `build-asl3` script from the
`asl3-asterisk` repository. It builds and installs Asterisk with `app_rpt`,
copies (or links) the tests from this repository into the test suite, and prepares
a Python virtual environment.

1. Put the source repositorie in one parent directory:

   ```text
   <parent>/
     asl3-asterisk/
   ```

   `build-asl3` clones all necesary repositories.

2. Build, install, and set up the test suite:

   ```bash
   cd asl3-asterisk
   ./build-asl3 -l -t source build install
   ```

   `-l` tells `build-asl3` to symbolic link files in the build directory to the 
        repository directory.  This is "optional", but recommended for iterative
        developement.
   `-t` tells `build-asl3` to set up the test suite. The script:

   - clones the Asterisk test suite if needed,
   - copies `tests/apps/rpt` and `tests/channels` from `app_rpt` into the
     test suite,
   - applies `tests/apps/tests_apps.diff` and
     `tests/channels/tests_channels.diff` to add the tests to the test
     lists,
   - installs the test suite prerequisites and creates `.venv`.

3. The test suite is in `<parent>/testsuite-<asterisk-version>+asl3-<app_rpt-version>`.
   For example: `testsuite-22.12.0+asl3-3.11.0`.

The tests need the Asterisk binary and modules to be installed. Run as
root, or as a user that can start Asterisk and write to `/tmp`.

### Manual setup

If you do not use `build-asl3`:

1. Clone the Asterisk test suite:

   ```bash
   git clone https://github.com/asterisk/testsuite.git
   cd testsuite
   ```

2. Copy the tests from this repository:

   ```bash
   cp -r ../app_rpt/tests/apps/rpt tests/apps/
   cp -r ../app_rpt/tests/channels/chan_tlb tests/channels/
   cp -r ../app_rpt/tests/channels/echolink tests/channels/
   ```

   Copy only the channel test directories that exist in your checkout.

3. Add the tests to the test lists:

   ```bash
   git apply ../app_rpt/tests/apps/tests_apps.diff
   git apply ../app_rpt/tests/channels/tests_channels.diff
   ```

   The diffs add `rpt` to `tests/apps/tests.yaml` and add the channel test
   directories to `tests/channels/tests.yaml`.

4. Install the test suite prerequisites and create the Python virtual
   environment:

   ```bash
   ./contrib/scripts/install_prereq install
   ./setupVenv.sh
   ```

## Run the tests

Run all commands from the test suite directory. Activate the virtual
environment first:

```bash
cd <parent>/testsuite-22.12.0+asl3-3.11.0
source .venv/bin/activate
```

You can also use `./runInVenv.sh` before the command instead of activating
the environment.

List the tests:

```bash
./runtests.py -l
```

Run all `app_rpt` tests:

```bash
./runtests.py -t tests/apps/rpt
```

Run one `app_rpt` test:

```bash
./runtests.py -t tests/apps/rpt/http_registration_ipv6
```

Run all channel tests from this repository:

```bash
./runtests.py -t tests/channels/chan_tlb
./runtests.py -t tests/channels/echolink
```

`./runtests.py -t tests/channels` runs all channel tests in the test suite,
including the built-in Asterisk channel tests.

Run one channel test:

```bash
./runtests.py -t tests/channels/chan_tlb/single_call
```

The result is printed at the end of the run. For example:

```text
Test tests/apps/rpt/link_connection_test passed
```

Test logs and Asterisk logs are in:

```text
/var/tmp/asterisk-testsuite/<run-id>/run_<number>/full.txt
```

If you change a test, run `./build-asl3 -t source build install` again to
copy the new files into the test suite. You do not need to rebuild
Asterisk if you only change test files.
