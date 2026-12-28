
#include "asterisk.h"

#include "asterisk/channel.h"
#include "asterisk/pbx.h"
#include "asterisk/cli.h"		   /* use ast_cli_command */
#include "asterisk/module.h"	   /* use ast_module_check */
#include "asterisk/dns_core.h"	   /* use for dns lookup */
#include "asterisk/dns_query_set.h" /* use for dns lookup */
#include "asterisk/dns_resolver.h" /* use for dns lookup */
#include "asterisk/dns_srv.h"	   /* use for srv dns lookup */
#include "asterisk/vector.h"	   /* required for dns */
#include "asterisk/utils.h"		   /* required for ARRAY_LEN */

#include "app_rpt.h"
#include "rpt_lock.h"
#include "rpt_config.h"
#include "rpt_manager.h"
#include "rpt_utils.h" /* use myatoi */
#include "rpt_rig.h"   /* use setrem */
#include "rpt_auth.h"  /* TOTP per-user authentication */

#include <arpa/nameser.h> /* needed for dns - must be after app_rpt.h */
#include <ctype.h>
#include <ifaddrs.h>
#include <math.h>
#include <netinet/in.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <termios.h>

/*! \brief Echolink queryoption for retrieving call sign */
#define ECHOLINK_QUERY_CALLSIGN 2

/*! \brief The Link Box queryoptions */
#define TLB_QUERY_NODE_EXISTS 1
#define TLB_QUERY_GET_CALLSIGN 2

extern struct rpt rpt_vars[MAXRPTS];
extern enum rpt_dns_method rpt_node_lookup_method;
extern int rpt_max_dns_node_length;

static struct ast_flags config_flags = { CONFIG_FLAG_WITHCOMMENTS };

AST_MUTEX_DEFINE_STATIC(nodelookuplock);
AST_MUTEX_DEFINE_STATIC(dns_node_domain_lock);

static char rpt_dns_node_domain[MAX_DNS_NODE_DOMAIN_CONFIG_LEN + 1] = DEFAULT_DNS_NODE_DOMAIN;

int retrieve_astcfgint(struct rpt *myrpt, const char *category, const char *name, int min, int max, int defl)
{
	const char *var;
	int ret;
	char include_zero = 0;

	if (min < 0) {
		/* if min is negative, this means include 0 as a valid entry */
		min = -min;
		include_zero = 1;
	}

	var = ast_variable_retrieve(myrpt->cfg, category, name);
	if (var) {
		ret = myatoi(var);
		if (include_zero && !ret) {
			return 0;
		}
		if (ret < min) {
			ret = min;
		}
		if (ret > max) {
			ret = max;
		}
	} else {
		ret = defl;
	}
	return ret;
}

int get_wait_interval(struct rpt *myrpt, enum rpt_delay type)
{
	int interval;
	const char *wait_times;
	char *wait_times_save;

	wait_times_save = NULL;
	wait_times = ast_variable_retrieve(myrpt->cfg, myrpt->name, "wait_times");

	if (wait_times) {
		wait_times_save = ast_strdup(wait_times);
		if (!wait_times_save) {
			return 0;
		}
	}

	switch (type) {
	case DLY_TELEM:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "telemwait", 500, 5000, 1000);
		} else {
			interval = 1000;
		}
		break;

	case DLY_ID:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "idwait", 250, 5000, 500);
		} else {
			interval = 500;
		}
		break;

	case DLY_UNKEY:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "unkeywait", 50, 5000, 1000);
		} else {
			interval = 1000;
		}
		break;

	case DLY_LINKUNKEY:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "linkunkeywait", 500, 5000, 1000);
		} else {
			interval = 1000;
		}
		break;

	case DLY_CALLTERM:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "calltermwait", 500, 5000, 1500);
		} else {
			interval = 1500;
		}
		break;

	case DLY_COMP:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "compwait", 500, 5000, 200);
		} else {
			interval = 200;
		}
		break;

	case DLY_PARROT:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "parrotwait", 500, 5000, 200);
		} else {
			interval = 200;
		}
		break;
	case DLY_MDC1200:
		if (wait_times) {
			interval = retrieve_astcfgint(myrpt, wait_times_save, "mdc1200wait", 500, 5000, 200);
		} else {
			interval = 350;
		}
		break;
	default:
		interval = 0;
		break;
	}
	if (wait_times_save) {
		ast_free(wait_times_save);
	}
	return interval;
}

int retrieve_memory(struct rpt *myrpt, char *memory)
{
	char tmp[15], *s, *s1, *s2;
	const char *val;

	ast_debug(1, "memory=%s block=%s\n", memory, myrpt->p.memory);

	val = ast_variable_retrieve(myrpt->cfg, myrpt->p.memory, memory);
	if (!val) {
		return -1;
	}
	ast_copy_string(tmp, val, sizeof(tmp));

	s = strchr(tmp, ',');
	if (!s) {
		return 1;
	}
	*s++ = 0;
	s1 = strchr(s, ',');
	if (!s1) {
		return 1;
	}
	*s1++ = 0;
	s2 = strchr(s1, ',');
	if (!s2) {
		s2 = s1;
	} else {
		*s2++ = 0;
	}
	ast_copy_string(myrpt->freq, tmp, sizeof(myrpt->freq));
	ast_copy_string(myrpt->rxpl, s, sizeof(myrpt->rxpl));
	ast_copy_string(myrpt->txpl, s, sizeof(myrpt->txpl));
	myrpt->remmode = REM_MODE_FM;
	myrpt->offset = REM_SIMPLEX;
	myrpt->powerlevel = REM_MEDPWR;
	myrpt->txplon = myrpt->rxplon = 0;
	myrpt->splitkhz = 0;
	if (s2 != s1) {
		myrpt->splitkhz = atoi(s1);
	}
	while (*s2) {
		switch (*s2++) {
		case 'A':
		case 'a':
			strcpy(myrpt->rxpl, "100.0");
			strcpy(myrpt->txpl, "100.0");
			myrpt->remmode = REM_MODE_AM;
			break;
		case 'B':
		case 'b':
			strcpy(myrpt->rxpl, "100.0");
			strcpy(myrpt->txpl, "100.0");
			myrpt->remmode = REM_MODE_LSB;
			break;
		case 'F':
		case 'f':
			myrpt->remmode = REM_MODE_FM;
			break;
		case 'L':
		case 'l':
			myrpt->powerlevel = REM_LOWPWR;
			break;
		case 'H':
		case 'h':
			myrpt->powerlevel = REM_HIPWR;
			break;

		case 'M':
		case 'm':
			myrpt->powerlevel = REM_MEDPWR;
			break;

		case '-':
			myrpt->offset = REM_MINUS;
			break;

		case '+':
			myrpt->offset = REM_PLUS;
			break;

		case 'S':
		case 's':
			myrpt->offset = REM_SIMPLEX;
			break;

		case 'T':
		case 't':
			myrpt->txplon = 1;
			break;

		case 'R':
		case 'r':
			myrpt->rxplon = 1;
			break;

		case 'U':
		case 'u':
			strcpy(myrpt->rxpl, "100.0");
			strcpy(myrpt->txpl, "100.0");
			myrpt->remmode = REM_MODE_USB;
			break;
		default:
			return 1;
		}
	}
	return 0;
}

int get_mem_set(struct rpt *myrpt, char *digitbuf)
{
	int res = 0;
	ast_debug(1, " digitbuf=%s\n", digitbuf);
	res = retrieve_memory(myrpt, digitbuf);
	if (!res) {
		res = setrem(myrpt);
	}
	ast_debug(1, " freq=%s  res=%i\n", myrpt->freq, res);
	return res;
}

void local_dtmfkey_helper(struct rpt *myrpt, char c)
{
	int i;
	const char *val;

	i = strlen(myrpt->dtmfkeybuf);
	if (i >= (sizeof(myrpt->dtmfkeybuf) - 1)) {
		return;
	}
	myrpt->dtmfkeybuf[i++] = c;
	myrpt->dtmfkeybuf[i] = 0;
	val = ast_variable_retrieve(myrpt->cfg, myrpt->p.dtmfkeys, myrpt->dtmfkeybuf);
	if (!val) {
		return;
	}
	ast_copy_string(myrpt->curdtmfuser, val, sizeof(myrpt->curdtmfuser));
	myrpt->dtmfkeyed = 1;
	myrpt->dtmfkeybuf[0] = 0;
}

int elink_query_callsign(char *node, char *callsign, int callsignlen)
{
	const struct ast_channel_tech *chan_tech = NULL;
	int res = -1;

	chan_tech = ast_get_channel_tech("echolink");

	if (!chan_tech) {
		ast_log(LOG_WARNING, "chan_echolink not loaded.  Cannot query callsign.\n");
		return res;
	}

	/* data is passed to and from the query option using the callsign field */
	ast_copy_string(callsign, node, callsignlen);

	res = chan_tech->queryoption(NULL, ECHOLINK_QUERY_CALLSIGN, callsign, &callsignlen);

	return res;
}

int tlb_query_node_exists(const char *node)
{
	const struct ast_channel_tech *chan_tech = NULL;
	int res = 0;
	int datalen;

	if (ast_strlen_zero(node)) {
		return res;
	}

	chan_tech = ast_get_channel_tech("tlb");

	if (!chan_tech) {
		ast_debug(5, "chan_tlb not loaded.\n");
		return res;
	}

	/* Supply a length pointer as required by the queryoption interface. */
	datalen = strlen(node) + 1;
	if (!chan_tech->queryoption(NULL, TLB_QUERY_NODE_EXISTS, (void *) node, &datalen)) {
		res = 1;
	}

	return res;
}

int tlb_query_callsign(const char *node, char *callsign, int callsignlen)
{
	const struct ast_channel_tech *chan_tech = NULL;
	int res = -1;

	chan_tech = ast_get_channel_tech("tlb");

	if (!chan_tech) {
		ast_debug(5, "chan_tlb not loaded. Cannot query callsign.\n");
		return res;
	}

	/* data is passed to and from the query option using the callsign field */
	ast_copy_string(callsign, node, callsignlen);

	res = chan_tech->queryoption(NULL, TLB_QUERY_GET_CALLSIGN, callsign, &callsignlen);

	return res;
}

/*!
 * \brief AllStar Network node lookup by dns.
 * Pass NULL and zero to check whether a node resolves without returning
 * connection data. When a buffer is supplied, a typical response is
 * "radio@123.123.123.123:4569/50000,123.123.123.123
 * This routine uses the SRV and A/AAAA records provided by AllStarLink
 *
 * \note This routine can be called by app_rpt multiple times as
 * it constructs the node number.  The routine will only perform a
 * lookup after it receives 4 digits.  The actual node number may be
 * longer than 4 digits.
 *
 * \param node				Node number to lookup
 * \param nodedata			Buffer to hold the matching node information
 * \param nodedatalength	Length of the nodedata buffer
 * \retval -1 				if not successful
 * \retval 0 				if successful
 */
static int node_lookup_bydns(const char *node, char *nodedata, size_t nodedatalength)
{
	struct ast_dns_result *result;
	const struct ast_dns_record *record;
	char domain[DNS_SRV_LOOKUP_NAME_BUFSIZE];
	int res;
	size_t node_length = strlen(node);
	char *hostname;
	unsigned short iaxport;
	RAII_VAR(struct ast_dns_query_set *, queries, ast_dns_query_set_create(), ao2_cleanup);
	int i;
	int have_v4 = 0;
	int have_v6 = 0;
	struct ifaddrs *ifap = NULL;
	struct ifaddrs *ifp;
	char addr_v4[AST_SOCKADDR_BUFLEN] = "";
	char addr_v6[AST_SOCKADDR_BUFLEN] = "";

	/* we require at least 4 digits; upper bound follows configured max_dns_node_length */
	if (node_length < 4 || node_length > (size_t) rpt_max_dns_node_length) {
		return -1;
	}

	/* To resolve node information we first lookup the SRV record */

	ast_mutex_lock(&dns_node_domain_lock);
	res = snprintf(domain, sizeof(domain), "_iax._udp.%s.%s", node, rpt_dns_node_domain);
	ast_mutex_unlock(&dns_node_domain_lock);
	if (res < 0 || (size_t) res >= sizeof(domain)) {
		return -1;
	}

	ast_debug(4, "Resolving DNS SRV records for: %s\n", domain);

	if (ast_dns_resolve(domain, T_SRV, C_IN, &result)) {
		ast_log(LOG_ERROR, "DNS SRV request failed\n");
		return -1;
	}
	if (!result) {
		ast_debug(4, "No SRV results returned for %s\n", domain);
		return -1;
	}

	/* get the response */
	record = ast_dns_result_get_records(result);
	if (!record) {
		ast_debug(4, "No SRV records returned for %s\n", domain);
		ast_dns_result_free(result);
		return -1;
	}

	hostname = ast_strdupa(ast_dns_srv_get_host(record));
	iaxport = ast_dns_srv_get_port(record);

	ast_dns_result_free(result);

	if (!queries) {
		ast_log(LOG_ERROR, "Couldn't allocate DNS query structure\n");
		return -1;
	}

	/* determine what types of DNS records we should be querying (A?, AAAA?) */

	if (getifaddrs(&ifap) == -1) {
		ast_log(LOG_ERROR, "getifaddrs() failed: %s\n", strerror(errno));
		return -1;
	}

	for (ifp = ifap; ifp != NULL; ifp = ifp->ifa_next) {
		if (!ifp->ifa_addr) {
			continue;
		}

		switch (ifp->ifa_addr->sa_family) {
		case AF_INET: {
			const struct sockaddr_in *sin = (struct sockaddr_in *) ifp->ifa_addr;

			if (have_v4) {
				/* if we are already querying for A records */
				continue;
			}

			if ((sin->sin_addr.s_addr & htonl(0xFF000000)) == htonl(0x7F000000)) {
				/* skip 127.0.0.0/8 (loopback) */
				break;
			}

			if ((sin->sin_addr.s_addr & htonl(IN_CLASSB_NET)) == htonl(0xA9FE0000)) {
				/* skip 169.254.0.0/16 (linklocal) */
				break;
			}

			if (ast_dns_query_set_add(queries, hostname, T_A, C_IN)) {
				ast_log(LOG_ERROR, "Couldn't add 'A' DNS query for '%s'\n", hostname);
				freeifaddrs(ifap);
				return -1;
			}

			have_v4 = 1;
			break;
		}

		case AF_INET6: {
			const struct sockaddr_in6 *sin6 = (struct sockaddr_in6 *) ifp->ifa_addr;

			if (have_v6) {
				/* if we are already querying for AAAA records */
				continue;
			}

			if (IN6_IS_ADDR_LOOPBACK(&sin6->sin6_addr)) {
				/* skip ::1 (loopback) */
				break;
			}

			if (IN6_IS_ADDR_LINKLOCAL(&sin6->sin6_addr)) {
				/* skip linklocal */
				break;
			}

			if (ast_dns_query_set_add(queries, hostname, T_AAAA, C_IN)) {
				ast_log(LOG_ERROR, "Couldn't add 'AAAA' DNS query for '%s'\n", hostname);
				freeifaddrs(ifap);
				return -1;
			}

			have_v6 = 1;
			break;
		}

		default:
			break;
		}

		if (have_v4 && have_v6) {
			break;
		}
	}

	freeifaddrs(ifap);

	/* and query for the A/AAAA records associated with the node */

	ast_debug(4, "Resolving %s%s%s records for host: %s, port: %d\n", have_v6 ? "AAAA" : "", have_v6 && have_v4 ? "/" : "",
		have_v4 ? "A" : "", hostname, iaxport);

	if (ast_query_set_resolve(queries)) {
		ast_log(LOG_ERROR, "Query set resolve failure for '%s'\n", hostname);
		return -1;
	}

	for (i = 0; i < ast_dns_query_set_num_queries(queries); ++i) {
		struct ast_dns_query *query;
		struct ast_dns_result *result;
		const struct ast_dns_record *record;

		query = ast_dns_query_set_get(queries, i);
		if (!query) {
			continue;
		}

		result = ast_dns_query_get_result(query);
		if (!result) {
			continue;
		}

		for (record = ast_dns_result_get_records(result); record != NULL; record = ast_dns_record_get_next(record)) {
			size_t data_size = ast_dns_record_get_data_size(record);
			const unsigned char *data = (unsigned char *) ast_dns_record_get_data(record);
			int rr_type = ast_dns_record_get_rr_type(record);

			if (rr_type == T_A && data_size == 4) {
				if (addr_v4[0]) {
					/* if we already have an A record reply */
					continue;
				}
				inet_ntop(AF_INET, data, addr_v4, sizeof(addr_v4));
			} else if (rr_type == T_AAAA && data_size == 16) {
				if (addr_v6[0]) {
					/* if we already have an AAAA record reply */
					continue;
				}
				inet_ntop(AF_INET6, data, addr_v6, sizeof(addr_v6));
			} else {
				ast_debug(3, "Unrecognized rr_type '%u' or data_size '%zu' from DNS query for host '%s'\n", rr_type, data_size, hostname);
				continue;
			}
		}

		if (addr_v4[0] && addr_v6[0]) {
			break;
		}
	}

	if (!addr_v6[0] && !addr_v4[0]) {
		ast_debug(4, "No A/AAAA results returned for %s\n", hostname);
		return -1;
	}

	if (!nodedata || !nodedatalength) {
		return 0;
	}

	if (addr_v6[0] && addr_v4[0]) {
		res = snprintf(nodedata, nodedatalength, "radio@([%s],%s):%d/%s,([%s],%s)", addr_v6, addr_v4, iaxport, node, addr_v6, addr_v4);
	} else if (addr_v6[0]) {
		res = snprintf(nodedata, nodedatalength, "radio@[%s]:%d/%s,[%s]", addr_v6, iaxport, node, addr_v6);
	} else {
		res = snprintf(nodedata, nodedatalength, "radio@%s:%d/%s,%s", addr_v4, iaxport, node, addr_v4);
	}

	if (res < 0 || (size_t) res >= nodedatalength) {
		nodedata[0] = '\0';
		return -1;
	}

	return 0;
}

static int node_lookup_bydns_cached(const char *node, char *nodedata, size_t nodedatalength, struct rpt_node_lookup_cache *cache)
{
	int result;

	if (!cache || strlen(node) >= sizeof(cache->node)) {
		return node_lookup_bydns(node, nodedata, nodedatalength);
	}

	if (cache->dns_lookup_attempted && !strcmp(cache->node, node)) {
		if (!cache->dns_lookup_result && nodedata && nodedatalength) {
			ast_copy_string(nodedata, cache->nodedata, nodedatalength);
		}
		return cache->dns_lookup_result;
	}

	result = node_lookup_bydns(node, cache->nodedata, sizeof(cache->nodedata));
	ast_copy_string(cache->node, node, sizeof(cache->node));
	cache->dns_lookup_result = result;
	cache->dns_lookup_attempted = 1;
	if (!result && nodedata && nodedatalength) {
		ast_copy_string(nodedata, cache->nodedata, nodedatalength);
	}

	return result;
}

static int node_lookup_internal(struct rpt *myrpt, char *digitbuf, char *nodedata, size_t nodedatalength, int wilds,
	struct rpt_node_lookup_cache *cache)
{
	const char *val;
	int longestnode, i, j, found = 0;
	struct stat mystat;
	struct ast_config *ourcfg;
	struct ast_variable *vp;

	/* try to look it up locally first */
	val = ast_variable_retrieve(myrpt->cfg, myrpt->p.nodes, digitbuf);
	if (val) {
		if (nodedata && nodedatalength) {
			ast_copy_string(nodedata, val, nodedatalength);
			ast_debug(4, "Resolved by internal: node %s to %s\n", digitbuf, nodedata);
		}
		return 0;
	}
	if (wilds) {
		vp = ast_variable_browse(myrpt->cfg, myrpt->p.nodes);
		while (vp) {
			if (ast_extension_match(vp->name, digitbuf)) {
				if (nodedata && nodedatalength) {
					ast_copy_string(nodedata, vp->value, nodedatalength);
					ast_debug(4, "Resolved by internal/wild: node %s to %s\n", digitbuf, nodedata);
				}
				return 0;
			}
			vp = vp->next;
		}
	}

	/* try to look up the node using dns */
	if (rpt_node_lookup_method == LOOKUP_BOTH || rpt_node_lookup_method == LOOKUP_DNS) {
		if (!node_lookup_bydns_cached(digitbuf, nodedata, nodedatalength, cache)) {
			if (nodedata && nodedatalength) {
				ast_debug(4, "Resolved by DNS: node %s to %s\n", digitbuf, nodedata);
			}
			return 0;
		}
	}

	/* try to lookup using the external file(s) */
	if (rpt_node_lookup_method == LOOKUP_BOTH || rpt_node_lookup_method == LOOKUP_FILE) {
		ast_mutex_lock(&nodelookuplock);
		if (!myrpt->p.extnodefilesn) {
			ast_mutex_unlock(&nodelookuplock);
			return -1;
		}

		/* determine longest node length again */
		longestnode = 0;
		vp = ast_variable_browse(myrpt->cfg, myrpt->p.nodes);
		while (vp) {
			j = strlen(vp->name);
			if (*vp->name == '_') {
				j--;
			}
			longestnode = MAX(longestnode, j);
			vp = vp->next;
		}
		found = 0;

		/* process each external node file */
		for (i = 0; i < myrpt->p.extnodefilesn; i++) {
			/* see if the external node file exists */
			if (stat(myrpt->p.extnodefiles[i], &mystat) == -1) {
				continue;
			}

			ourcfg = ast_config_load(myrpt->p.extnodefiles[i], config_flags);
			if (!ourcfg || (ourcfg == CONFIG_STATUS_FILEINVALID)) {
				/* if file is not present or not valid, try the next one */
				continue;
			}

			/* determine the longest node */
			vp = ast_variable_browse(ourcfg, myrpt->p.extnodes);
			while (vp) {
				j = strlen(vp->name);
				if (*vp->name == '_') {
					j--;
				}
				longestnode = MAX(longestnode, j);
				vp = vp->next;
			}

			/* if we have not found a match, attempt to load a matching node */
			if (!found) {
				val = ast_variable_retrieve(ourcfg, myrpt->p.extnodes, digitbuf);
				if (val) {
					found = 1;
					if (nodedata && nodedatalength) {
						snprintf(nodedata, nodedatalength, "%s", val);
						ast_debug(4, "Resolved from file: node %s to %s\n", digitbuf, nodedata);
					}
				}
			}
			ast_config_destroy(ourcfg);
		}
		myrpt->longestnode = MAX(longestnode, rpt_max_dns_node_length);
		ast_mutex_unlock(&nodelookuplock);
	}

	return (found ? 0 : -1);
}

int node_lookup(struct rpt *myrpt, char *digitbuf, char *nodedata, size_t nodedatalength, int wilds)
{
	return node_lookup_internal(myrpt, digitbuf, nodedata, nodedatalength, wilds, NULL);
}

int node_lookup_with_cache(struct rpt *myrpt, char *digitbuf, char *nodedata, size_t nodedatalength, int wilds,
	struct rpt_node_lookup_cache *cache)
{
	return node_lookup_internal(myrpt, digitbuf, nodedata, nodedatalength, wilds, cache);
}

int forward_node_lookup(char *digitbuf, struct ast_config *cfg, char *nodedata, size_t nodedatalength)
{
	char *efil, *strs[100];
	const char *enod, *val;
	int i, n;
	struct stat mystat;
	struct ast_config *ourcfg;

	memset(nodedata, 0, nodedatalength);
	val = NULL;

	/* try to look up the node using dns */
	if (rpt_node_lookup_method == LOOKUP_BOTH || rpt_node_lookup_method == LOOKUP_DNS) {
		if (!node_lookup_bydns(digitbuf, nodedata, nodedatalength)) {
			ast_debug(4, "Forward lookup resolved by DNS: node %s to %s\n", digitbuf, nodedata);
			return 0;
		}
	}

	/* try to lookup using the external file(s) */
	if (rpt_node_lookup_method == LOOKUP_BOTH || rpt_node_lookup_method == LOOKUP_FILE) {
		/* see if we have extnodefile setup in the proxy section - if not use the default name */
		val = ast_variable_retrieve(cfg, "proxy", "extnodefile");
		if (!val) {
			val = EXTNODEFILE;
		}

		/* see if we have an override for the extnodes section in the proxy section */
		enod = ast_variable_retrieve(cfg, "proxy", "extnodes");
		if (!enod) {
			enod = EXTNODES;
		}

		/* prepare to lookup using the external file(s) */
		ast_mutex_lock(&nodelookuplock);
		efil = ast_strdup(val);
		if (!efil) {
			ast_mutex_unlock(&nodelookuplock);
			return -1;
		}

		/* parse the external node file name(s) - we allow for multiple files */
		n = finddelim(efil, strs, ARRAY_LEN(strs));
		if (n < 1) {
			ast_free(efil);
			ast_mutex_unlock(&nodelookuplock);
			return -1;
		}
		val = NULL;

		/* process each external node file */
		for (i = 0; i < n; i++) {
			/* see if the external node file exists */
			if (stat(strs[i], &mystat) == -1) {
				continue;
			}

			ourcfg = ast_config_load(strs[i], config_flags);
			/* if file is not there, try the next one */
			if (!ourcfg) {
				continue;
			}

			/* if we have not found a match, attempt to load a matching node */
			if (!val) {
				val = ast_variable_retrieve(ourcfg, enod, digitbuf);
			}
			ast_config_destroy(ourcfg);
		}

		if (val) {
			ast_copy_string(nodedata, val, nodedatalength);
			ast_debug(4, "Forward lookup resolved from file: node %s to %s\n", digitbuf, nodedata);
		}

		ast_mutex_unlock(&nodelookuplock);
		ast_free(efil);
	}

	return (val ? 0 : -1);
}

void rpt_free_config_vars(struct rpt *myrpt)
{
	if (myrpt->p.extnodefiles_buf) {
		ast_free(myrpt->p.extnodefiles_buf);
		myrpt->p.extnodefiles_buf = NULL;
	}

	if (myrpt->p.locallinknodes_buf) {
		ast_free(myrpt->p.locallinknodes_buf);
		myrpt->p.locallinknodes_buf = NULL;
	}

	if (myrpt->p.lconn_buf) {
		ast_free(myrpt->p.lconn_buf);
		myrpt->p.lconn_buf = NULL;
	}

	if (myrpt->p.ldisc_buf) {
		ast_free(myrpt->p.ldisc_buf);
		myrpt->p.ldisc_buf = NULL;
	}

	rpt_auth_free(myrpt);
}

/*!
 * \brief Cap a countdown timer when config reloads to a shorter period.
 * Count-up timers that compare against the new limit each tick need no clamp.
 */
static void rpt_clamp_countdown(int *timer, int new_limit)
{
	if (!timer) {
		return;
	}
	/* Negative limits are not meaningful for countdowns; treat as disabled (0). */
	if (new_limit < 0) {
		new_limit = 0;
	}
	if (*timer > new_limit) {
		*timer = new_limit;
	}
}

/*!
 * \brief After a config reload, shrink active countdown timers that still
 * exceed the new configured period so a shorter value takes effect immediately.
 * Called with myrpt->lock held.
 */
static void rpt_clamp_timers_after_reload(struct rpt *myrpt)
{
	int hangtime;
	int tmsg_ceiling;

	if (!myrpt) {
		return;
	}

	rpt_clamp_countdown(&myrpt->totimer, myrpt->p.totime);

	hangtime = myrpt->p.s[myrpt->p.sysstate_cur].alternatetail ? myrpt->p.althangtime : myrpt->p.hangtime;
	rpt_clamp_countdown(&myrpt->tailtimer, hangtime);

	/* Clamp to the period that armed tmsgtimer (tail message vs squashed). */
	tmsg_ceiling = myrpt->tmsg_from_squash ? myrpt->p.tailsquashedtime : myrpt->p.tailmessagetime;
	rpt_clamp_countdown(&myrpt->tmsgtimer, tmsg_ceiling);

	if (myrpt->p.idtime > 0) {
		rpt_clamp_countdown(&myrpt->idtimer, myrpt->p.idtime);
	} else if (myrpt->p.idtime == 0) {
		myrpt->idtimer = 0;
	}

	rpt_clamp_countdown(&myrpt->sleeptimer, myrpt->p.sleeptime);
	rpt_clamp_countdown(&myrpt->parrottimer, myrpt->p.parrottime);

	/*
	 * update_timers only completes a delayed key-up when it sees
	 * first_keyup_timer go nonzero→zero. Reloading first_keyup_min_time to 0
	 * would clear the countdown without that edge, so finish the key-up here
	 * (same effect as rpt_keyed with delay cleared). Positive shortenings
	 * still use the normal clamp.
	 */
	if (myrpt->first_keyup_timer > 0 && myrpt->p.first_keyup_min_time <= 0) {
		myrpt->first_keyup_timer = 0;
		if (!myrpt->keyed) {
			myrpt->keyed = 1;
			time(&myrpt->lastkeyedtime);
			myrpt->lastkeyup = myrpt->lastkeyedtime;
			myrpt->keypost = RPT_KEYPOST_ACTIVE;
			myrpt->first_keyup_inactivity_timer = myrpt->p.first_keyup_inactivity_time;
		}
	} else {
		rpt_clamp_countdown(&myrpt->first_keyup_timer, myrpt->p.first_keyup_min_time);
	}
	rpt_clamp_countdown(&myrpt->first_keyup_inactivity_timer, myrpt->p.first_keyup_inactivity_time);

	/*
	 * time_out_reset_unkey_interval_timer / remote_* arm from the configured
	 * interval while timed out. Expiry with a positive interval and no remrx
	 * clears the TOT (both countdowns at 0). Reloading the interval to 0 must
	 * still zero any active countdowns so a rekey is not treated as "unkey too
	 * short", and must complete that same !remrx TOT reset — the positive-interval
	 * expiry path will not run once the config value is zero. Leave remrx
	 * recovery alone (rekey / kerchunk as before).
	 */
	if (myrpt->p.time_out_reset_unkey_interval > 0) {
		rpt_clamp_countdown(&myrpt->time_out_reset_unkey_interval_timer, myrpt->p.time_out_reset_unkey_interval);
		rpt_clamp_countdown(&myrpt->remote_time_out_reset_unkey_interval_timer, myrpt->p.time_out_reset_unkey_interval);
	} else {
		int waiting = myrpt->time_out_reset_unkey_interval_timer || myrpt->remote_time_out_reset_unkey_interval_timer;

		myrpt->time_out_reset_unkey_interval_timer = 0;
		myrpt->remote_time_out_reset_unkey_interval_timer = 0;
		if (waiting && !myrpt->totimer && myrpt->tounkeyed && !myrpt->remrx) {
			myrpt->totimer = myrpt->p.totime;
			myrpt->tounkeyed = 0;
			myrpt->tonotify = 0;
		}
	}

	if (myrpt->voxtostate) {
		rpt_clamp_countdown(&myrpt->voxtotimer, myrpt->p.voxrecover_ms);
	} else {
		rpt_clamp_countdown(&myrpt->voxtotimer, myrpt->p.voxtimeout_ms);
	}
}

void load_rpt_vars(int n, int init)
{
	const char *cat, *val;
	int i, j, longestnode;
	struct ast_variable *vp;
	struct ast_config *cfg;
	char *strs[100], *tmp;
	char s1[256];
	static char *cs_keywords[] = { "rptena", "rptdis", "apena", "apdis", "lnkena", "lnkdis", "totena", "totdis", "skena", "skdis",
		"ufena", "ufdis", "atena", "atdis", "noice", "noicd", "slpen", "slpds", NULL };

	ast_verb(3, "%s config for repeater %s\n", (init) ? "Loading initial" : "Re-Loading", rpt_vars[n].name);
	ast_mutex_lock(&rpt_vars[n].lock);

	cfg = ast_config_load("rpt.conf", config_flags);
	if (!cfg) {
		if (init) {
			ast_log(LOG_ERROR, "Unable to open radio repeater configuration rpt.conf. Radio Repeater disabled.\n");
			ast_mutex_unlock(&rpt_vars[n].lock);
			pthread_exit(NULL);
		}
		ast_log(LOG_ERROR,
			"Unable to open radio repeater configuration rpt.conf. Reload for repeater %s aborted; "
			"existing state preserved.\n",
			rpt_vars[n].name);
		ast_mutex_unlock(&rpt_vars[n].lock);
		return;
	} else if (cfg == CONFIG_STATUS_FILEINVALID) {
		if (init) {
			ast_log(LOG_ERROR, "Errors detected in the radio repeater configuration rpt.conf. Radio Repeater disabled.\n");
			ast_mutex_unlock(&rpt_vars[n].lock);
			pthread_exit(NULL);
		}
		ast_log(LOG_ERROR,
			"Errors detected in the radio repeater configuration rpt.conf. Reload for repeater %s aborted; "
			"existing state preserved.\n",
			rpt_vars[n].name);
		ast_mutex_unlock(&rpt_vars[n].lock);
		return;
	}

	if (rpt_vars[n].cfg) {
		ast_config_destroy(rpt_vars[n].cfg);
	}

	rpt_vars[n].cfg = cfg;
	cat = rpt_vars[n].name;

	rpt_free_config_vars(&rpt_vars[n]);

	memset(&rpt_vars[n].p, 0, sizeof(rpt_vars[n].p));

	if (init) {
		char *cp;
		int savearea = (char *) &rpt_vars[n].p - (char *) &rpt_vars[n];

		cp = (char *) &rpt_vars[n].p;
		memset(cp + sizeof(rpt_vars[n].p), 0, sizeof(rpt_vars[n]) - (sizeof(rpt_vars[n].p) + savearea));
		rpt_vars[n].tele.next = &rpt_vars[n].tele;
		rpt_vars[n].tele.prev = &rpt_vars[n].tele;
		rpt_vars[n].rpt_thread = AST_PTHREADT_NULL;
		rpt_vars[n].tailmessagen = 0;
		rpt_vars[n].outstreampipe[0] = -1;
		rpt_vars[n].outstreampipe[1] = -1;
	}
#ifdef __RPT_NOTCH
	/* zot out filters stuff */
	memset(&rpt_vars[n].filters, 0, sizeof(rpt_vars[n].filters));
#endif

#define RPT_CONFIG_VAR(var, name) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (val) { \
		rpt_vars[n].p.var = val; \
	}

#define RPT_CONFIG_VAR_DEFAULT(var, name, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (val) { \
		rpt_vars[n].p.var = val; \
	} else { \
		rpt_vars[n].p.var = default; \
	}

#define RPT_CONFIG_VAR_COND_DEFAULT(var, name, cond, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (val) { \
		rpt_vars[n].p.var = val; \
	} else if ((cond)) { \
		rpt_vars[n].p.var = default; \
	}

#define RPT_CONFIG_VAR_CHAR_DEFAULT(var, name, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (val) { \
		rpt_vars[n].p.var = *val; \
	} else { \
		rpt_vars[n].p.var = default; \
	}

#define RPT_CONFIG_VAR_INT(var, name) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = atoi(val); \
	}

#define RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(var, name, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = pow(10.0, atof(val) / 20.0); \
	} else { \
		rpt_vars[n].p.var = pow(10.0, (double) (default) / 20.0); \
	}

#define RPT_CONFIG_VAR_INT_DEFAULT(var, name, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = atoi(val); \
	} else { \
		rpt_vars[n].p.var = default; \
	}

#define RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(var, name, default_val, min_val, max_val) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = atoi(val); \
		if (rpt_vars[n].p.var < min_val) { \
			rpt_vars[n].p.var = min_val; \
		} else if (rpt_vars[n].p.var > max_val) { \
			rpt_vars[n].p.var = max_val; \
		} \
	} else { \
		rpt_vars[n].p.var = default_val; \
	}

/* Helper macro for integer config values with enforced minimum floor */
#define RPT_CONFIG_VAR_INT_MIN_FLOOR(var, name, default_val, min_floor) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = atoi(val); \
	} else { \
		rpt_vars[n].p.var = default_val; \
	} \
	if (rpt_vars[n].p.var < min_floor) { \
		rpt_vars[n].p.var = min_floor; \
	}

#define RPT_CONFIG_VAR_BOOL(var, name) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = ast_true(val); \
	}

#define RPT_CONFIG_VAR_BOOL_DEFAULT(var, name, default) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!ast_strlen_zero(val)) { \
		rpt_vars[n].p.var = ast_true(val); \
	} else { \
		rpt_vars[n].p.var = default; \
	}

#define RPT_CONFIG_EXPLODE_STRING(buf_var, count_var, arr_var, name, def_val, transform) \
	val = ast_variable_retrieve(cfg, cat, name); \
	if (!val) { \
		val = def_val; \
	} \
	if (val) { \
		tmp = ast_strdup(val); \
		if (tmp) { \
			rpt_vars[n].p.buf_var = tmp; \
			rpt_vars[n].p.count_var = \
				explode_string(transform(tmp), (char **) rpt_vars[n].p.arr_var, ARRAY_LEN(rpt_vars[n].p.arr_var), ',', 0); \
		} \
	}

	RPT_CONFIG_VAR_DEFAULT(ourcontext, "context", cat);
	RPT_CONFIG_VAR(ourcallerid, "callerid");
	RPT_CONFIG_VAR(acctcode, "accountcode");
	RPT_CONFIG_VAR(ident, "idrecording");

	RPT_CONFIG_VAR_INT_MIN_FLOOR(hangtime, "hangtime", HANGTIME, 1);
	RPT_CONFIG_VAR_INT_MIN_FLOOR(althangtime, "althangtime", HANGTIME, 1);

	RPT_CONFIG_VAR_INT_DEFAULT(totime, "totime", TOTIME);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(time_out_reset_unkey_interval, "time_out_reset_unkey_interval", TIMEOUTRESETUNKEYINTERVAL, 0, 3000)
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(time_out_reset_kerchunk_interval, "time_out_reset_kerchunk_interval",
		TIMEOUTRESETKERCHUNKINTERVAL, 0, 3000);
	RPT_CONFIG_VAR_INT_DEFAULT(voxtimeout_ms, "voxtimeout", VOX_TIMEOUT_MS);
	RPT_CONFIG_VAR_INT_DEFAULT(voxrecover_ms, "voxrecover", VOX_RECOVER_MS);
	RPT_CONFIG_VAR_INT_DEFAULT(simplexpatchdelay, "simplexpatchdelay", SIMPLEX_PATCH_DELAY);
	RPT_CONFIG_VAR_INT_DEFAULT(simplexphonedelay, "simplexphonedelay", SIMPLEX_PHONE_DELAY);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(first_keyup_min_time, "first_keyup_min_time", 0, 0, 1000);
	RPT_CONFIG_VAR_INT_MIN_FLOOR(first_keyup_inactivity_time, "first_keyup_inactivity_time", 0, 0);
	/* Convert to milliseconds for internal use */
	rpt_vars[n].p.first_keyup_inactivity_time = rpt_vars[n].p.first_keyup_inactivity_time * 1000;
	/* configure how "L" messages are sent */
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(linkpost_max_message_len, "linkpost_max_message_len", 0, 0, 10000);
	if (rpt_vars[n].p.linkpost_max_message_len && (rpt_vars[n].p.linkpost_max_message_len < 500)) {
		/* if message truncation enabled, set minimum */
		rpt_vars[n].p.linkpost_max_message_len = 500;
	}
	/* Due to a limit imposed by some old clients, 40 seconds is the maximum time allowed
	 * Without the old client limitation, the upper limit could be increased in the future
	 * Refer to PR #974 for further details
	 */
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(linkpost_time, "linkpost_time", 30, 10, 40);

	/* configure how we interact with the "stats" server (beacon.allstarlink.org) */
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(statpost_time, "statpost_time", 60, 30, 600);
	RPT_CONFIG_VAR(statpost_url, "statpost_url");
	RPT_CONFIG_VAR_BOOL_DEFAULT(statpost_keyevents, "statpost_keyevents", 0);

	rpt_vars[n].p.tailmessagetime = retrieve_astcfgint(&rpt_vars[n], cat, "tailmessagetime", 0, 200000000, 0);
	rpt_vars[n].p.tailsquashedtime = retrieve_astcfgint(&rpt_vars[n], cat, "tailsquashedtime", 0, 200000000, 0);
	rpt_vars[n].p.duplex = retrieve_astcfgint(&rpt_vars[n], cat, "duplex", 0, 4, 2);
	rpt_vars[n].p.idtime = retrieve_astcfgint(&rpt_vars[n], cat, "idtime", -60000, 2400000, IDTIME); /* Enforce a min max including zero */
	rpt_vars[n].p.politeid = retrieve_astcfgint(&rpt_vars[n], cat, "politeid", 30000, 300000, POLITEID); /* Enforce a min max */

	j = retrieve_astcfgint(&rpt_vars[n], cat, "elke", 0, 40000000, 0);
	rpt_vars[n].p.elke = j * 1210;

	RPT_CONFIG_VAR(tonezone, "tonezone");

	rpt_vars[n].p.tailmessages[0] = 0;
	rpt_vars[n].p.tailmessagemax = 0;
	val = ast_variable_retrieve(cfg, cat, "tailmessagelist");
	if (val) {
		rpt_vars[n].p.tailmessagemax = finddelim((char *) val, (char **) rpt_vars[n].p.tailmessages,
			ARRAY_LEN(rpt_vars[n].p.tailmessages)); /*! \todo This is illegal, cannot cast the const away */
	}

	RPT_CONFIG_VAR(aprstt, "aprstt");
	RPT_CONFIG_VAR_DEFAULT(memory, "memory", MEMORY);
	RPT_CONFIG_VAR_DEFAULT(morse, "morse", MORSE);
	RPT_CONFIG_VAR_DEFAULT(telemetry, "telemetry", TELEMETRY);
	RPT_CONFIG_VAR_DEFAULT(macro, "macro", MACRO);
	RPT_CONFIG_VAR_DEFAULT(tonemacro, "tonemacro", TONEMACRO);
	RPT_CONFIG_VAR_DEFAULT(mdcmacro, "mdcmacro", MDCMACRO);
	RPT_CONFIG_VAR(startupmacro, "startup_macro");

	val = ast_variable_retrieve(cfg, cat, "iobase");
	/* do not use atoi() here, we need to be able to have
	   the input specified in hex or decimal so we use
	   sscanf with a %i */
	if ((!val) || (sscanf(val, N_FMT(i), &rpt_vars[n].p.iobase) != 1)) {
		rpt_vars[n].p.iobase = DEFAULT_IOBASE;
	}

	RPT_CONFIG_VAR(ioport, "ioport");

	RPT_CONFIG_VAR(functions, "functions");
	if (!val) {
		rpt_vars[n].p.functions = FUNCTIONS;
		rpt_vars[n].p.simple = 1;
	}

	RPT_CONFIG_VAR_DEFAULT(link_functions, "link_functions", rpt_vars[n].p.functions);
	RPT_CONFIG_VAR_COND_DEFAULT(phone_functions, "phone_functions", 0, rpt_vars[n].p.functions);
	RPT_CONFIG_VAR_COND_DEFAULT(dphone_functions, "dphone_functions", 0, rpt_vars[n].p.functions);
	RPT_CONFIG_VAR(alt_functions, "alt_functions");
	RPT_CONFIG_VAR_CHAR_DEFAULT(funcchar, "funcchar", FUNCCHAR);
	RPT_CONFIG_VAR_CHAR_DEFAULT(endchar, "endchar", ENDCHAR);
	RPT_CONFIG_VAR_BOOL(nobusyout, "nobusyout");
	RPT_CONFIG_VAR_BOOL(notelemtx, "notelemtx");
	RPT_CONFIG_VAR_BOOL(propagate_dtmf, "propagate_dtmf");
	RPT_CONFIG_VAR_BOOL(propagate_phonedtmf, "propagate_phonedtmf");
	RPT_CONFIG_VAR_BOOL(linktolink, "linktolink");
	RPT_CONFIG_VAR_DEFAULT(nodes, "nodes", NODES);
	RPT_CONFIG_VAR_DEFAULT(extnodes, "extnodes", EXTNODES);

	RPT_CONFIG_EXPLODE_STRING(extnodefiles_buf, extnodefilesn, extnodefiles, "extnodefile", EXTNODEFILE, )
	RPT_CONFIG_EXPLODE_STRING(locallinknodes_buf, locallinknodesn, locallinknodes, "locallinknodes", NULL, )
	RPT_CONFIG_EXPLODE_STRING(lconn_buf, nlconn, lconn, "lconn", NULL, strupr)
	RPT_CONFIG_EXPLODE_STRING(ldisc_buf, nldisc, ldisc, "ldisc", NULL, strupr)

	RPT_CONFIG_VAR(patchconnect, "patchconnect");
	RPT_CONFIG_VAR(archivedir, "archivedir");
	RPT_CONFIG_VAR_BOOL_DEFAULT(archiveaudio, "archiveaudio", 1);
	RPT_CONFIG_VAR(archivedatefmt, "archivedatefmt");
	RPT_CONFIG_VAR(archiveformat, "archiveformat");
	RPT_CONFIG_VAR_INT(authlevel, "authlevel");

	val = ast_variable_retrieve(cfg, cat, "parrot");
	if (val) {
		rpt_vars[n].p.parrotmode = ast_true(val) ? PARROT_MODE_ON_ALWAYS : PARROT_MODE_OFF;
	} else {
		rpt_vars[n].p.parrotmode = PARROT_MODE_OFF;
	}

	RPT_CONFIG_VAR_INT_DEFAULT(parrottime, "parrottime", PARROTTIME);
	RPT_CONFIG_VAR(rptnode, "rptnode");
	RPT_CONFIG_VAR_INT(remote_mars, "mars");
	RPT_CONFIG_VAR_INT_DEFAULT(monminblocks, "monminblocks", DEFAULT_MONITOR_MIN_DISK_BLOCKS);
	RPT_CONFIG_VAR_INT_DEFAULT(remoteinacttimeout, "remote_inact_timeout", DEFAULT_REMOTE_INACT_TIMEOUT);
	RPT_CONFIG_VAR_INT_DEFAULT(civaddr, "civaddr", DEFAULT_CIV_ADDR);
	RPT_CONFIG_VAR_INT_DEFAULT(remotetimeout, "remote_timeout", DEFAULT_REMOTE_TIMEOUT);
	RPT_CONFIG_VAR_INT_DEFAULT(remotetimeoutwarning, "remote_timeout_warning", DEFAULT_REMOTE_TIMEOUT_WARNING);
	RPT_CONFIG_VAR_INT_DEFAULT(remotetimeoutwarningfreq, "remote_timeout_warning_freq", DEFAULT_REMOTE_TIMEOUT_WARNING_FREQ);

	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(erxgain, "erxgain", DEFAULT_ERXGAIN);
	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(etxgain, "etxgain", DEFAULT_ETXGAIN);

	RPT_CONFIG_VAR_INT_DEFAULT(eannmode, "eannmode", DEFAULT_EANNMODE);
	if (rpt_vars[n].p.eannmode < 0) {
		rpt_vars[n].p.eannmode = 0;
	} else if (rpt_vars[n].p.eannmode > 3) {
		rpt_vars[n].p.eannmode = 3;
	}

	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(trxgain, "trxgain", DEFAULT_TRXGAIN);
	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(ttxgain, "ttxgain", DEFAULT_TTXGAIN);

	RPT_CONFIG_VAR_INT_DEFAULT(tannmode, "tannmode", DEFAULT_TANNMODE);
	if (rpt_vars[n].p.tannmode < 1) {
		rpt_vars[n].p.tannmode = 1;
	} else if (rpt_vars[n].p.tannmode > 3) {
		rpt_vars[n].p.tannmode = 3;
	}

	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(linkmongain, "linkmongain", DEFAULT_LINKMONGAIN);

	RPT_CONFIG_VAR(connpgm, "connpgm");
	RPT_CONFIG_VAR(discpgm, "discpgm");
	RPT_CONFIG_VAR(mdclog, "mdclog");
	RPT_CONFIG_VAR_BOOL(lnkactenable, "lnkactenable");
	RPT_CONFIG_VAR(lnkacttimerwarn, "lnkacttimerwarn");
	rpt_vars[n].p.lnkacttime = retrieve_astcfgint(&rpt_vars[n], cat, "lnkacttime", 0, 90000, 0); /* Enforce a min max including zero */

	RPT_CONFIG_VAR(lnkactmacro, "lnkactmacro");
	RPT_CONFIG_VAR_BOOL(nolocallinkct, "nolocallinkct");

	rpt_vars[n].p.rptinacttime = retrieve_astcfgint(&rpt_vars[n], cat, "rptinacttime", -120, 90000, 0); /* Enforce a min max including zero */

	RPT_CONFIG_VAR(rptinactmacro, "rptinactmacro");
	RPT_CONFIG_VAR_BOOL(nounkeyct, "nounkeyct");
	RPT_CONFIG_VAR_BOOL(holdofftelem, "holdofftelem");
	RPT_CONFIG_VAR_BOOL(beaconing, "beaconing");
	RPT_CONFIG_VAR_INT(rxburstfreq, "rxburstfreq");
	RPT_CONFIG_VAR_INT_DEFAULT(rxbursttime, "rxbursttime", DEFAULT_RXBURST_TIME);
	RPT_CONFIG_VAR_INT_DEFAULT(rxburstthreshold, "rxburstthreshold", DEFAULT_RXBURST_THRESHOLD);
	RPT_CONFIG_VAR_INT_DEFAULT(litztime, "litztime", DEFAULT_LITZ_TIME);
	RPT_CONFIG_VAR_DEFAULT(litzchar, "litzchar", DEFAULT_LITZ_CHAR);
	RPT_CONFIG_VAR(litzcmd, "litzcmd");
	RPT_CONFIG_VAR_BOOL(itxctcss, "itxctcss");
	RPT_CONFIG_VAR_BOOL(gpsfeet, "gpsfeet");
	RPT_CONFIG_VAR_INT_DEFAULT(default_split_2m, "split2m", DEFAULT_SPLIT_2M);
	RPT_CONFIG_VAR_INT_DEFAULT(default_split_70cm, "split70cm", DEFAULT_SPLIT_70CM);
	RPT_CONFIG_VAR_BOOL(dtmfkey, "dtmfkey");
	RPT_CONFIG_VAR_DEFAULT(dtmfkeys, "dtmfkeys", DTMFKEYS);
	RPT_CONFIG_VAR(outstreamcmd, "outstreamcmd");
	RPT_CONFIG_VAR(eloutbound, "eloutbound");
	RPT_CONFIG_VAR_DEFAULT(events, "events", "events");
	RPT_CONFIG_VAR(timezone, "timezone");
	RPT_CONFIG_VAR(auth_users, "auth_users");
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(auth_timeout, "auth_timeout", 300, 30, 86400);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(auth_lockout_threshold, "auth_lockout_threshold", 5, 0, 1000);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(auth_lockout_duration, "auth_lockout_duration", 60, 0, 86400);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(auth_otp_step, "auth_otp_step", 30, 10, 120);
	RPT_CONFIG_VAR_INT_DEFAULT_MIN_MAX(auth_otp_window, "auth_otp_window", 1, 0, 3);

#ifdef __RPT_NOTCH
	val = ast_variable_retrieve(cfg, this, "rxnotch");
	if (val) {
		i = finddelim((char *) val, strs,
			MIN(ARRAY_LEN(strs), ARRAY_LEN(rpt_vars[n].filters) * 2)); /*! \todo This is illegal, cannot cast the const away */
		i &= ~1;													   /* force an even number, rounded down */
		if (i >= 2) {
			for (j = 0; j < i; j += 2) {
				rpt_mknotch(atof(strs[j]), atof(strs[j + 1]), &rpt_vars[n].filters[j >> 1].gain,
					&rpt_vars[n].filters[j >> 1].const0, &rpt_vars[n].filters[j >> 1].const1, &rpt_vars[n].filters[j >> 1].const2);
				sprintf(rpt_vars[n].filters[j >> 1].desc, "%s Hz, BW = %s", strs[j], strs[j + 1]);
			}
		}
	}
#endif

	RPT_CONFIG_VAR_INT(votertype, "votertype");
	RPT_CONFIG_VAR_INT(votermode, "votermode");
	RPT_CONFIG_VAR_INT_DEFAULT(votermargin, "votermargin", DEFAULT_VOTERGAIN);
	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(telemnomgain, "telemnomdb", DEFAULT_TELEMNOMDB);
	RPT_CONFIG_VAR_FLOAT_DB_DEFAULT(telemduckgain, "telemduckdb", DEFAULT_TELEMDUCKDB);
	RPT_CONFIG_VAR_INT_DEFAULT(telemdefault, "telemdefault", DEFAULT_RPT_TELEMDEFAULT);
	RPT_CONFIG_VAR_BOOL_DEFAULT(telemdynamic, "telemdynamic", DEFAULT_RPT_TELEMDYNAMIC);

	if (!rpt_vars[n].p.telemdefault) {
		rpt_vars[n].telemmode = 0;
	} else if (rpt_vars[n].p.telemdefault == 2) {
		rpt_vars[n].telemmode = 1;
	} else {
		rpt_vars[n].telemmode = 0x7fffffff;
	}

	RPT_CONFIG_VAR_INT_DEFAULT(linkmode[LINKMODE_GUI], "guilinkdefault", DEFAULT_GUI_LINK_MODE);
	RPT_CONFIG_VAR_BOOL_DEFAULT(linkmodedynamic[LINKMODE_GUI], "guilinkdynamic", DEFAULT_GUI_LINK_MODE_DYNAMIC);
	RPT_CONFIG_VAR_INT_DEFAULT(linkmode[LINKMODE_PHONE], "phonelinkdefault", DEFAULT_PHONE_LINK_MODE);
	RPT_CONFIG_VAR_BOOL_DEFAULT(linkmodedynamic[LINKMODE_PHONE], "phonelinkdynamic", DEFAULT_PHONE_LINK_MODE_DYNAMIC);
	RPT_CONFIG_VAR_INT_DEFAULT(linkmode[LINKMODE_ECHOLINK], "echolinkdefault", DEFAULT_ECHOLINK_LINK_MODE);
	RPT_CONFIG_VAR_BOOL_DEFAULT(linkmodedynamic[LINKMODE_ECHOLINK], "echolinkdynamic", DEFAULT_ECHOLINK_LINK_MODE_DYNAMIC);
	RPT_CONFIG_VAR_INT_DEFAULT(linkmode[LINKMODE_TLB], "tlbdefault", DEFAULT_TLB_LINK_MODE);
	RPT_CONFIG_VAR_BOOL_DEFAULT(linkmodedynamic[LINKMODE_TLB], "tlbdynamic", DEFAULT_TLB_LINK_MODE_DYNAMIC);

	val = ast_variable_retrieve(cfg, cat, "locallist");
	if (val) {
		memset(rpt_vars[n].p.locallist, 0, sizeof(rpt_vars[n].p.locallist));
		rpt_vars[n].p.nlocallist = finddelim((char *) val, (char **) rpt_vars[n].p.locallist,
			ARRAY_LEN(rpt_vars[n].p.locallist)); /*! \todo This is illegal, cannot cast the const away */
	}

	val = ast_variable_retrieve(cfg, cat, "ctgroup");
	if (val) {
		ast_copy_string(rpt_vars[n].p.ctgroup, val, sizeof(rpt_vars[n].p.ctgroup));
	} else {
		strcpy(rpt_vars[n].p.ctgroup, "0");
	}

	val = ast_variable_retrieve(cfg, cat, "inxlat");
	if (val) {
		memset(&rpt_vars[n].p.inxlat, 0, sizeof(rpt_vars[n].p.inxlat));
		i = finddelim((char *) val, strs, ARRAY_LEN(strs)); /*! \todo This is illegal, cannot cast the const away */
		if (i > 3) {
			rpt_vars[n].p.dopfxtone = ast_true(strs[3]);
		}
		if (i > 2) {
			ast_copy_string(rpt_vars[n].p.inxlat.passchars, strs[2], sizeof(rpt_vars[n].p.inxlat.passchars));
		}
		if (i > 1) {
			ast_copy_string(rpt_vars[n].p.inxlat.endcharseq, strs[1], sizeof(rpt_vars[n].p.inxlat.endcharseq));
		}
		if (i) {
			ast_copy_string(rpt_vars[n].p.inxlat.funccharseq, strs[0], sizeof(rpt_vars[n].p.inxlat.funccharseq));
		}
	}

	val = ast_variable_retrieve(cfg, cat, "outxlat");
	if (val) {
		memset(&rpt_vars[n].p.outxlat, 0, sizeof(rpt_vars[n].p.outxlat));
		i = finddelim((char *) val, strs, ARRAY_LEN(strs)); /*! \todo This is illegal, cannot cast the const away */
		if (i > 2) {
			ast_copy_string(rpt_vars[n].p.outxlat.passchars, strs[2], sizeof(rpt_vars[n].p.outxlat.passchars));
		}
		if (i > 1) {
			ast_copy_string(rpt_vars[n].p.outxlat.endcharseq, strs[1], sizeof(rpt_vars[n].p.outxlat.endcharseq));
		}
		if (i) {
			ast_copy_string(rpt_vars[n].p.outxlat.funccharseq, strs[0], sizeof(rpt_vars[n].p.outxlat.funccharseq));
		}
	}

	RPT_CONFIG_VAR_INT_DEFAULT(sleeptime, "sleeptime", SLEEPTIME);
	RPT_CONFIG_VAR(csstanzaname, "controlstates");	/* stanza name for control states */
	RPT_CONFIG_VAR(skedstanzaname, "scheduler");	/* stanza name for scheduler */
	RPT_CONFIG_VAR(txlimitsstanzaname, "txlimits"); /* stanza name for txlimits */

	rpt_vars[n].p.iospeed = B9600;
	if (!strcasecmp(rpt_vars[n].remoterig, REMOTE_RIG_FT950)) {
		rpt_vars[n].p.iospeed = B38400;
	} else if (!strcasecmp(rpt_vars[n].remoterig, REMOTE_RIG_FT100)) {
		rpt_vars[n].p.iospeed = B4800;
	} else if (!strcasecmp(rpt_vars[n].remoterig, REMOTE_RIG_FT897)) {
		rpt_vars[n].p.iospeed = B4800;
	}

	RPT_CONFIG_VAR_BOOL(dias, "dias");
	RPT_CONFIG_VAR_BOOL(dusbabek, "dusbabek");

	val = ast_variable_retrieve(cfg, cat, "iospeed");
	if (val) {
		switch (atoi(val)) {
		case 2400:
			rpt_vars[n].p.iospeed = B2400;
			break;
		case 4800:
			rpt_vars[n].p.iospeed = B4800;
			break;
		case 9600:
			rpt_vars[n].p.iospeed = B9600;
			break;
		case 19200:
			rpt_vars[n].p.iospeed = B19200;
			break;
		case 38400:
			rpt_vars[n].p.iospeed = B38400;
			break;
		case 57600:
			rpt_vars[n].p.iospeed = B57600;
			break;
		default:
			ast_log(LOG_ERROR, "%s is not valid baud rate for iospeed\n", val);
			break;
		}
	}

	longestnode = 0;

	vp = ast_variable_browse(cfg, rpt_vars[n].p.nodes);

	while (vp) {
		j = strlen(vp->name);
		longestnode = MAX(longestnode, j);
		vp = vp->next;
	}

	rpt_vars[n].longestnode = MAX(longestnode, rpt_max_dns_node_length);

	/* For this repeater, Determine the length of the longest function */
	rpt_vars[n].longestfunc = 0;
	vp = ast_variable_browse(cfg, rpt_vars[n].p.functions);
	while (vp) {
		j = strlen(vp->name);
		if (j > rpt_vars[n].longestfunc) {
			rpt_vars[n].longestfunc = j;
		}
		vp = vp->next;
	}

	/* For this repeater, Determine the length of the longest function */
	rpt_vars[n].link_longestfunc = 0;
	vp = ast_variable_browse(cfg, rpt_vars[n].p.link_functions);
	while (vp) {
		j = strlen(vp->name);
		if (j > rpt_vars[n].link_longestfunc) {
			rpt_vars[n].link_longestfunc = j;
		}
		vp = vp->next;
	}
	rpt_vars[n].phone_longestfunc = 0;
	if (rpt_vars[n].p.phone_functions) {
		vp = ast_variable_browse(cfg, rpt_vars[n].p.phone_functions);
		while (vp) {
			j = strlen(vp->name);
			if (j > rpt_vars[n].phone_longestfunc) {
				rpt_vars[n].phone_longestfunc = j;
			}
			vp = vp->next;
		}
	}
	rpt_vars[n].dphone_longestfunc = 0;
	if (rpt_vars[n].p.dphone_functions) {
		vp = ast_variable_browse(cfg, rpt_vars[n].p.dphone_functions);
		while (vp) {
			j = strlen(vp->name);
			if (j > rpt_vars[n].dphone_longestfunc) {
				rpt_vars[n].dphone_longestfunc = j;
			}
			vp = vp->next;
		}
	}
	rpt_vars[n].alt_longestfunc = 0;
	if (rpt_vars[n].p.alt_functions) {
		vp = ast_variable_browse(cfg, rpt_vars[n].p.alt_functions);
		while (vp) {
			j = strlen(vp->name);
			if (j > rpt_vars[n].alt_longestfunc) {
				rpt_vars[n].alt_longestfunc = j;
			}
			vp = vp->next;
		}
	}
	rpt_vars[n].macro_longest = 1;
	vp = ast_variable_browse(cfg, rpt_vars[n].p.macro);
	while (vp) {
		j = strlen(vp->name);
		if (j > rpt_vars[n].macro_longest) {
			rpt_vars[n].macro_longest = j;
		}
		vp = vp->next;
	}

	/* Browse for control states */
	if (rpt_vars[n].p.csstanzaname) {
		vp = ast_variable_browse(cfg, rpt_vars[n].p.csstanzaname);
	} else {
		vp = NULL;
	}

	for (i = 0; vp && (i < MAX_SYSSTATES); i++) { /* Iterate over the number of control state lines in the stanza */
		int k, nukw, statenum;
		statenum = atoi(vp->name);
		ast_copy_string(s1, vp->value, sizeof(s1));
		nukw = finddelim(s1, strs, ARRAY_LEN(strs));

		for (k = 0; k < nukw; k++) {				   /* for each user specified keyword */
			for (j = 0; cs_keywords[j] != NULL; j++) { /* try to match to one in our internal table */
				if (!strcmp(strs[k], cs_keywords[j])) {
					switch (j) {
					case 0: /* rptena */
						rpt_vars[n].p.s[statenum].txdisable = 0;
						break;

					case 1: /* rptdis */
						rpt_vars[n].p.s[statenum].txdisable = 1;
						break;

					case 2: /* apena */
						rpt_vars[n].p.s[statenum].autopatchdisable = 0;
						break;

					case 3: /* apdis */
						rpt_vars[n].p.s[statenum].autopatchdisable = 1;
						break;

					case 4: /* lnkena */
						rpt_vars[n].p.s[statenum].linkfundisable = 0;
						break;

					case 5: /* lnkdis */
						rpt_vars[n].p.s[statenum].linkfundisable = 1;
						break;

					case 6: /* totena */
						rpt_vars[n].p.s[statenum].totdisable = 0;
						break;

					case 7: /* totdis */
						rpt_vars[n].p.s[statenum].totdisable = 1;
						break;

					case 8: /* skena */
						rpt_vars[n].p.s[statenum].schedulerdisable = 0;
						break;

					case 9: /* skdis */
						rpt_vars[n].p.s[statenum].schedulerdisable = 1;
						break;

					case 10: /* ufena */
						rpt_vars[n].p.s[statenum].userfundisable = 0;
						break;

					case 11: /* ufdis */
						rpt_vars[n].p.s[statenum].userfundisable = 1;
						break;

					case 12: /* atena */
						rpt_vars[n].p.s[statenum].alternatetail = 1;
						break;

					case 13: /* atdis */
						rpt_vars[n].p.s[statenum].alternatetail = 0;
						break;

					case 14: /* noice */
						rpt_vars[n].p.s[statenum].noincomingconns = 1;
						break;

					case 15: /* noicd */
						rpt_vars[n].p.s[statenum].noincomingconns = 0;
						break;

					case 16: /* slpen */
						rpt_vars[n].p.s[statenum].sleepena = 1;
						break;

					case 17: /* slpds */
						rpt_vars[n].p.s[statenum].sleepena = 0;
						break;

					default:
						ast_log(LOG_WARNING, "Unhandled control state keyword %s", cs_keywords[i]);
						break;
					}
				}
			}
		}
		vp = vp->next;
	}

	if (!init) {
		rpt_clamp_timers_after_reload(&rpt_vars[n]);
	}

	ast_mutex_unlock(&rpt_vars[n].lock);

	rpt_auth_reload(&rpt_vars[n]);
}

int rpt_push_alt_macro(struct rpt *myrpt, char *sptr)
{
	char *altstr, *cp;

	ast_debug(1, "rpt_push_alt_macro %s\n", sptr);
	altstr = ast_strdup(sptr);
	if (!altstr) {
		return -1;
	}
	for (cp = altstr; *cp; cp++) {
		*cp |= 0x80;
	}
	macro_append(myrpt, altstr);
	ast_free(altstr);
	return 0;
}

void rpt_update_boolean(struct rpt *myrpt, char *varname, int newval)
{
	struct ast_channel *chan;
	char buf[2];

	if (!varname || !*varname) {
		return;
	}

	buf[0] = '0';
	buf[1] = '\0';
	if (newval > 0) {
		buf[0] = '1';
	}

	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->rxchannel) {
		rpt_mutex_unlock(&myrpt->lock);
		return;
	}

	chan = ast_channel_ref(myrpt->rxchannel);
	rpt_mutex_unlock(&myrpt->lock);
	if (!chan) {
		return;
	}

	pbx_builtin_setvar_helper(chan, varname, buf);
	rpt_manager_trigger(myrpt, chan, varname, buf);
	if (newval >= 0) {
		rpt_event_process(myrpt, chan);
	}
	ast_channel_unref(chan);
}

void rpt_set_dns_node_domain(const char *dns_name)
{
	ast_mutex_lock(&dns_node_domain_lock);
	ast_copy_string(rpt_dns_node_domain, dns_name, sizeof(rpt_dns_node_domain));
	ast_mutex_unlock(&dns_node_domain_lock);
}

int rpt_is_valid_dns_name(const char *dns_name)
{
	int label_length, label_start;

	if (!dns_name || *dns_name == '\0' || *dns_name == '.' || strlen(dns_name) > MAX_DNS_NODE_DOMAIN_LEN) {
		return 0;
	}

	label_length = 0;
	label_start = 0;

	for (const char *ptr = dns_name; *ptr; ++ptr) {
		if (*ptr == '.') {
			/* no empty labels */
			if (label_start) {
				return 0;
			}
			label_length = 0;
			label_start = 1;
		} else {
			/* only allow ASCII alphanumerics and hyphens per the standard */
			if (!isascii(*ptr) || (!isalnum(*ptr) && *ptr != '-')) {
				return 0;
			}
			if (*ptr == '-') {
				if (label_length == 0) {
					/* labels cannot start with a hyphen */
					return 0;
				} else if (*(ptr + 1) == '\0' || *(ptr + 1) == '.') {
					/* labels cannot end with a hyphen */
					return 0;
				}
			}
			label_length++;
			/* labels cannot exceed the max label length */
			if (label_length > MAX_DNS_LABEL_LEN) {
				return 0;
			}
			label_start = 0;
		}
	}

	return 1;
}
