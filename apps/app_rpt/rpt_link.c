
/*!
 * \file
 *
 * \brief RPT link functions
 */

#include "asterisk.h"

#include <search.h>

#include "asterisk/channel.h"
#include "asterisk/pbx.h"
#include "asterisk/format_cache.h" /* use ast_format_slin */
#include "asterisk/lock.h"

#include "app_rpt.h"
#include "rpt_utils.h"
#include "rpt_manager.h"
#include "rpt_lock.h"
#include "rpt_config.h"
#include "rpt_bridging.h"
#include "rpt_call.h"
#include "rpt_vox.h"
#include "rpt_link.h"
#include "rpt_telemetry.h"
#include "rpt_functions.h"

#define ENABLE_CHECK_TLINK_LIST 0

#define OBUFSIZE(size) (size + sizeof("123456,")) /* size of buffer + room for node count + comma */
#define BUFSIZE(size) (size)

void init_linkmode(struct rpt *myrpt, struct rpt_link *mylink, int linktype)
{
	if (!myrpt) {
		return;
	}
	if (!mylink) {
		return;
	}
	set_linkmode(mylink, myrpt->p.linkmode[linktype]);
}

void set_linkmode(struct rpt_link *mylink, enum rpt_linkmode linkmode)
{
	if (!mylink) {
		return;
	}
	switch (linkmode) {
	case LINKMODE_OFF:
		mylink->linkmode = 0;
		break;
	case LINKMODE_ON:
		mylink->linkmode = 0x7fffffff;
		break;
	case LINKMODE_FOLLOW:
		mylink->linkmode = 0x7ffffffe;
		break;
	case LINKMODE_DEMAND:
		mylink->linkmode = 1;
		break;
	default:
	}
}

int link_may_altlink(struct rpt_link *mylink)
{
	if (!mylink || !mylink->chan) {
		return 0;
	}
	/*
	 * Same test as the early-out in altlink() below, but limited to the inputs that
	 * are fixed for the life of the link: phonemode and name are set when the link
	 * is created and a channel never changes technology. A plain node to node link
	 * therefore can never be an altlink, so it never needs the whisper audiohook.
	 */
	if (!mylink->phonemode && IS_NODE_EXTEN(mylink->name) && !CHAN_TECH(mylink->chan, "echolink") && !CHAN_TECH(mylink->chan, "tlb")) {
		return 0;
	}
	return 1;
}

int altlink(struct rpt *myrpt, struct rpt_link *mylink)
{
	if (!myrpt) {
		return 0;
	}
	if (!link_may_altlink(mylink)) {
		return 0;
	}
	if ((myrpt->p.duplex == 3) && mylink->phonemode && myrpt->keyed) {
		return 0;
	}
	if ((myrpt->p.duplex < 2) && (myrpt->tele.next == &myrpt->tele)) {
		return 0;
	}
	if (mylink->linkmode < 2) {
		return 0;
	}
	if (mylink->linkmode == 0x7fffffff) {
		return 1;
	}
	if (mylink->linkmode < 0x7ffffffe) {
		return 1;
	}
	if (myrpt->telemmode > 1) {
		return 1;
	}
	return 0;
}

static void check_tlink_list(struct rpt *myrpt)
{
#if ENABLE_CHECK_TLINK_LIST
	struct rpt_tele *tlist;

	/* This is supposed to be a doubly linked list,
	 * so make sure it's not corrupted.
	 * If it is, that should trigger the assertion.
	 * This is temporary, for troubleshooting issue #261.
	 * Once that is fixed, this should be removed.
	 */
	tlist = myrpt->tele.next;
	for (tlist = myrpt->tele.next; tlist != &myrpt->tele; tlist = tlist->next) {
		if (!tlist) {
			ast_log(LOG_ERROR, "tlist linked list is corrupted (not properly doubly linked)\n");
		}
		ast_assert(tlist != NULL);
	}
#endif
}

void rpt_link_destroy(void *obj)
{
	struct rpt_link *doomed_link = obj;
	if (doomed_link->linklist) {
		ast_free(doomed_link->linklist);
		doomed_link->linklist = NULL;
	}
}

void tele_link_add(struct rpt *myrpt, struct rpt_tele *t)
{
	ast_assert(t != NULL);
	check_tlink_list(myrpt);
	insque(t, myrpt->tele.next);
	check_tlink_list(myrpt);
}

void tele_link_remove(struct rpt *myrpt, struct rpt_tele *t)
{
	ast_assert(t != NULL);
	check_tlink_list(myrpt);
	remque(t);
	check_tlink_list(myrpt);
}

int altlink1(struct rpt *myrpt, struct rpt_link *mylink)
{
	struct rpt_tele *tlist;
	int nonlocals;

	if (!myrpt) {
		return 0;
	}
	if (!mylink) {
		return 0;
	}
	if (!mylink->chan) {
		return 0;
	}
	/*
	 * Walk tele under myrpt->lock: tele_link_add/remove mutate the list while
	 * holding that lock; process_link_channel calls us unlocked (~every 19 ms).
	 * An unlocked walk can hit a NULL next and SIGSEGV on tlist->mode (#1244).
	 */
	nonlocals = 0;
	rpt_mutex_lock(&myrpt->lock);
	tlist = myrpt->tele.next;
	check_tlink_list(myrpt);
	while (tlist && tlist != &myrpt->tele) {
		if ((tlist->mode == PLAYBACK) || (tlist->mode == STATS_GPS_LEGACY) || (tlist->mode == ID1) || (tlist->mode == TEST_TONE)) {
			nonlocals++;
		}
		tlist = tlist->next;
	}
	rpt_mutex_unlock(&myrpt->lock);
	if ((!myrpt->p.duplex && !myrpt->p.linktolink) || (!nonlocals)) {
		return 0;
	}
	if (!mylink->phonemode && IS_NODE_EXTEN(mylink->name) && !CHAN_TECH(mylink->chan, "echolink") && !CHAN_TECH(mylink->chan, "tlb")) {
		/* if doesn't qual as a foreign link */
		return 1;
	}
	if (mylink->linkmode < 2) {
		return 0;
	}
	if (mylink->linkmode == 0x7fffffff) {
		return 1;
	}
	if (mylink->linkmode < 0x7ffffffe) {
		return 1;
	}
	if (myrpt->telemmode > 1) {
		return 1;
	}
	return 0;
}

void rpt_qwrite(struct rpt_link *l, struct ast_frame *f)
{
	struct ast_frame *f1;

	if (!l->chan) {
		return;
	}
	f1 = ast_frdup(f);
	if (!f1) {
		return;
	}
	memset(&f1->frame_list, 0, sizeof(f1->frame_list));
	AST_LIST_INSERT_TAIL(&l->textq, f1, frame_list);
}

void rpt_link_demote_retries(struct rpt_link *l)
{
	l->perma = 0;
	if (l->max_retries > MAX_RETRIES) {
		l->max_retries = MAX_RETRIES;
	}
	l->retries = l->max_retries + 1;
}

void rpt_link_peer_ip(struct rpt *myrpt, struct rpt_link *l, char *buf, size_t len)
{
	struct ast_channel *chan = NULL;

	rpt_mutex_lock(&myrpt->lock);
	if (l->chan) {
		chan = ast_channel_ref(l->chan);
	}
	rpt_mutex_unlock(&myrpt->lock);

	if (!chan) {
		ast_copy_string(buf, "(none)", len);
		return;
	}

	buf[0] = '\0';
	/* IAXPEER(CURRENTCHANNEL) dereferences the IAX call without checking it, and
	 * the call can be torn down at any time; CHANNEL(peerip) locks and checks it. */
	if (CHAN_TECH(chan, "IAX2") && ast_func_read(chan, "CHANNEL(peerip)", buf, len)) {
		buf[0] = '\0';
	}
	ast_channel_unref(chan);
}

void rpt_link_stop_retries_common(struct rpt_link *l, enum rpt_link_disconnect disced)
{
	rpt_link_demote_retries(l);
	l->disced = disced;
	/*
	 * Do not softhangup here. Queued !!DISCONNECT!! (and other textq frames) must
	 * be written by the link thread before the channel is hung up (#1236).
	 * Do not arm disctime — that timer is only for unexpected inbound loss.
	 */
}

void rpt_link_queue_disconnect(struct rpt_link *l)
{
	struct ast_frame wf = {
		.frametype = AST_FRAME_TEXT,
		.src = __PRETTY_FUNCTION__,
		.datalen = sizeof(DISCSTR),
		.data.ptr = DISCSTR,
	};

	rpt_qwrite(l, &wf);
}

int linkcount(struct rpt *myrpt)
{
	return myrpt->links ? ao2_container_count(myrpt->links) : 0;
}

void FindBestRssi(struct rpt *myrpt)
{
	struct rpt_link *l;
	struct rpt_link *bl = NULL;
	int maxrssi;
	char newboss;
	struct ao2_iterator l_it;

	maxrssi = 0;
	newboss = 0;

	myrpt->voted_rssi = 0;
	if (myrpt->votewinner && myrpt->rxchankeyed) {
		myrpt->voted_rssi = myrpt->rxrssi;
	} else if (myrpt->voted_link != NULL && myrpt->voted_link->lastrealrx) {
		myrpt->voted_rssi = myrpt->voted_link->rssi;
	}
	if (myrpt->rxchankeyed) {
		maxrssi = myrpt->rxrssi;
	}
	RPT_LIST_TRAVERSE(myrpt->links, l, l_it) {
		if (l->lastrealrx && (l->rssi > maxrssi)) {
			maxrssi = l->rssi;
			bl = l;
		}
		l->votewinner = 0;
	}
	ao2_iterator_destroy(&l_it);

	if (!myrpt->voted_rssi || (myrpt->voted_link == NULL && !myrpt->votewinner) || (maxrssi > (myrpt->voted_rssi + myrpt->p.votermargin))) {
		newboss = 1;
		myrpt->votewinner = 0;
		if (bl == NULL && myrpt->rxchankeyed) {
			myrpt->votewinner = 1;
		} else if (bl != NULL) {
			bl->votewinner = 1;
		}
		myrpt->voted_link = bl;
		myrpt->voted_rssi = maxrssi;
	}

	ast_debug(5, "[%s] best rssi=%i from %s%s\n", myrpt->name, maxrssi, bl == NULL ? "rpt" : bl->name, newboss ? "*" : "");
}

void do_dtmf_phone(struct rpt *myrpt, struct rpt_link *mylink, char c)
{
	struct rpt_link *l;
	struct ao2_iterator l_it;
	struct ast_channel **chans;
	int i, n = 0;

	rpt_mutex_lock(&myrpt->lock);
	chans = ast_calloc(ao2_container_count(myrpt->links), sizeof(*chans));
	if (!chans) {
		rpt_mutex_unlock(&myrpt->lock);
		return;
	}
	/* go thru all the links */
	RPT_LIST_TRAVERSE(myrpt->links, l, l_it) {
		if (!l->phonemode) {
			continue;
		}
		/* dont send to self */
		if (mylink && (l == mylink)) {
			continue;
		}
		if (l->chan) {
			chans[n++] = ast_channel_ref(l->chan);
		}
	}
	ao2_iterator_destroy(&l_it);
	rpt_mutex_unlock(&myrpt->lock);

	for (i = 0; i < n; i++) {
		if (chans[i]) {
			ast_senddigit(chans[i], c, 0);
			ast_channel_unref(chans[i]);
		}
	}
	ast_free(chans);
}

void rssi_send(struct rpt *myrpt)
{
	struct rpt_link *l;
	struct ao2_iterator l_it;
	struct ast_frame wf = {
		.frametype = AST_FRAME_TEXT,
		.src = __PRETTY_FUNCTION__,
	};
	char str[200];

	snprintf(str, sizeof(str), "R %i", myrpt->rxrssi);
	wf.datalen = strlen(str) + 1;
	wf.data.ptr = str;
	/* otherwise, send it to all of em */
	rpt_mutex_lock(&myrpt->lock);
	RPT_LIST_TRAVERSE(myrpt->links, l, l_it) {
		if (l->name[0] == '0') {
			continue;
		}
		ast_debug(6, "[%s] rssi=%i to %s\n", myrpt->name, myrpt->rxrssi, l->name);
		if (l->chan) {
			rpt_qwrite(l, &wf);
		}
	}
	rpt_mutex_unlock(&myrpt->lock);
	ao2_iterator_destroy(&l_it);
}

static int link_qwrite_cb(void *obj, void *arg, int flags)
{
	struct rpt_link *link = obj;
	struct ast_frame *wf = arg;

	if (link->chan) {
		rpt_qwrite(link, wf);
	}

	return 0;
}

void send_link_dtmf(struct rpt *myrpt, char c)
{
	char str[300];
	struct ast_frame wf = {
		.frametype = AST_FRAME_TEXT,
		.src = __PRETTY_FUNCTION__,
	};

	struct rpt_link *l;
	struct ao2_iterator l_it;

	snprintf(str, sizeof(str), "D %s %s %d %c", myrpt->cmdnode, myrpt->name, ++(myrpt->dtmfidx), c);
	wf.datalen = strlen(str) + 1;
	wf.data.ptr = str;

	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->links) {
		rpt_mutex_unlock(&myrpt->lock);
		return;
	}

	/* first, see if our dude is there */
	RPT_LIST_TRAVERSE(myrpt->links, l, l_it) {
		if (l->name[0] == '0') {
			continue;
		}
		/* if we found it, write it and were done */
		if (!strcmp(l->name, myrpt->cmdnode)) {
			if (l->chan) {
				rpt_qwrite(l, &wf);
			}
			ao2_ref(l, -1);
			ao2_iterator_destroy(&l_it);
			rpt_mutex_unlock(&myrpt->lock);
			return;
		}
	}
	ao2_iterator_destroy(&l_it);

	/* if not, give it to everyone */
	ao2_callback(myrpt->links, OBJ_MULTIPLE | OBJ_NODATA, link_qwrite_cb, &wf);
	rpt_mutex_unlock(&myrpt->lock);
}

void send_link_keyquery(struct rpt *myrpt)
{
	char str[300];
	struct ast_frame wf = {
		.frametype = AST_FRAME_TEXT,
		.src = __PRETTY_FUNCTION__,
	};

	rpt_mutex_lock(&myrpt->lock);
	memset(myrpt->topkey, 0, sizeof(myrpt->topkey));
	myrpt->topkeystate = 1;
	time(&myrpt->topkeytime);
	rpt_mutex_unlock(&myrpt->lock);
	snprintf(str, sizeof(str), "K? * %s 0 0", myrpt->name);
	wf.datalen = strlen(str) + 1;
	wf.data.ptr = str;
	/* give it to everyone */
	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->links) {
		rpt_mutex_unlock(&myrpt->lock);
		return;
	}

	ao2_callback(myrpt->links, OBJ_MULTIPLE | OBJ_NODATA, link_qwrite_cb, &wf);
	rpt_mutex_unlock(&myrpt->lock);
}

void rpt_link_add(struct ao2_container *links, struct rpt_link *l)
{
	ast_assert(l != NULL);
	ao2_link(links, l);
}

void rpt_link_remove(struct ao2_container *links, struct rpt_link *l)
{
	ast_assert(l != NULL);
	ao2_unlink(links, l);
}

void rpt_link_set_lastrx(struct rpt *myrpt, struct rpt_link *l, int rx)
{
	int keyed = !!rx;

	if (l->lastrx == keyed) {
		return;
	}
	if (l->lastrx) {
		if (myrpt->remrx_links) {
			myrpt->remrx_links--;
		}
		if (l->mode < MODE_LOCAL_MONITOR && myrpt->remrx_links_txable) {
			myrpt->remrx_links_txable--;
		}
		if (l->voterlink && myrpt->voteremrx_links) {
			myrpt->voteremrx_links--;
		}
	}
	l->lastrx = keyed;
	if (keyed) {
		myrpt->remrx_links++;
		if (l->mode < MODE_LOCAL_MONITOR) {
			myrpt->remrx_links_txable++;
		}
		if (l->voterlink) {
			myrpt->voteremrx_links++;
		}
		if (IS_NODE_EXTEN(l->name)) {
			ast_copy_string(myrpt->lastnodewhichkeyedusup, l->name, sizeof(myrpt->lastnodewhichkeyedusup));
		}
	}
	myrpt->remrx = myrpt->remrx_links > 0;
	myrpt->voteremrx = myrpt->voteremrx_links > 0;
}

static int __mklinklist_limit(struct rpt *myrpt, struct ast_str *buf, int bytes, enum __mklinklist_flags flags)
{
	int new_len;

	if (!(flags & LIMIT_STRING_LENGTH)) {
		/* we are not limiting the length */
		return 0;
	}

	if (myrpt->p.linkpost_max_message_len == 0) {
		/* we are not truncating the message size */
		return 0;
	}

	if (bytes == 0) {
		/* we are not appending any characters */
		return 0;
	}

	new_len = ast_str_strlen(buf) + bytes;
	if (new_len > myrpt->p.linkpost_max_message_len) {
		/* if adding the [string for the] next node might lead to a fragmented IAX2 message frame */
		return 1;
	}

	return 0;
}

static void __mklinklist_mode_adjust(char *cp, int mode)
{
	if (*cp == 'T') {
		*cp = mode;
	}
	if ((*cp == 'R') && (mode == 'C')) {
		*cp = mode;
	}
}

int __mklinklist(struct rpt *myrpt, struct rpt_link *mylink, struct ast_str **buf, enum __mklinklist_flags flags)
{
	struct rpt_link *l;
	struct ao2_iterator l_it;
	const char *sep = "";
	char mode, *str;
	int i, spos, len, links_count = 0;

	if (myrpt->remote) {
		return 0;
	}

	if (!myrpt->links) {
		return 0;
	}

	/* go thru all links */
	RPT_LIST_TRAVERSE(myrpt->links, l, l_it) {
		if (l->name[0] == '0') {
			/* if is not a real link, ignore it */
			continue;
		}
		if (!(flags & USE_FORMAT_RPT_LINKPOST)) {
			if (l->mode == MODE_LOCAL_MONITOR) {
				/* dont report local nodes */
				continue;
			}
			if (l == mylink) {
				/* dont count our stuff */
				continue;
			}
			if (mylink && !strcmp(l->name, mylink->name)) {
				continue;
			}
		}
		spos = ast_str_strlen(*buf); /* current buf size (before we add our stuff) */
		/* figure out "mode" to report */
		mode = 'T'; /* use Transceive by default */
		if (l->mode == MODE_MONITOR) {
			mode = 'R'; /* indicate RX for our mode */
		} else if (l->mode == MODE_LOCAL_MONITOR) {
			mode = 'L'; /* indicate RX for our mode */
		}
		if (!l->thisconnected) {
			mode = 'C'; /* indicate connecting */
		}

		len = strlen(l->name);
		if (links_count++ > 0) {
			sep = ",";
			len++;
		}

		if (flags & USE_FORMAT_RPT_ALINK) {
			/*
			 * RPT_ALINK format
			 * - show only adjacent nodes
			 * - for each node, include name, mode, and last keyed status
			 */
			if (__mklinklist_limit(myrpt, *buf, len + 2 + sizeof("000000RU"), flags)) {
				/* if adding the name, mode, lastrx, and separator will result in fragmentation */
				ast_str_append(buf, 0, "%s%s%c%c", sep, "000000", 'R', 'U');
				break;
			}

			/* add the adjacent node */
			ast_str_append(buf, 0, "%s%s%c%c", sep, l->name, mode, l->lastrx1 ? 'K' : 'U');
		} else {
			/*
			 * RPT_LINK format
			 * - show all nodes (including those linked)
			 * - for each node, include mode and name
			 */
			if (__mklinklist_limit(myrpt, *buf, len + 1 + sizeof("R000000"), flags)) {
				/* if adding the name, mode, lastrx, and separator will result in fragmentation */
				ast_str_append(buf, 0, "%s%c%s", sep, 'R', "000000");
				break;
			}

			/* add the adjacent node */
			ast_str_append(buf, 0, "%s%c%s", sep, mode, l->name);

			if (flags & USE_FORMAT_RPT_LINKPOST) {
				continue;
			}

			/* and append any nodes linked to the adjacent node */
			str = ast_str_buffer(l->linklist);
			len = ast_str_strlen(l->linklist);
			if (len > 0) {
				int truncated = 0;

				/*
				 * Check to see if all of the associated / linked nodes can be
				 * appended to the string.  If not all will fit, chop off those
				 * nodes that will not result in fragmentation.
				 */
				while ((len > 0) && __mklinklist_limit(myrpt, *buf, len + sizeof("R000000"), flags)) {
					truncated = 1;

					while ((len > 0) && (str[len - 1] != ',')) {
						--len; /* remove characters of the last link */
					}
					if (len > 0) {
						--len; /* and remove the separator */
					}
				}

				if (len > 0) {
					ast_str_append(buf, 0, ",%.*s", len, str);

					links_count++; /* include the 1st linked node in the count */
					for (i = 0; i < len; i++) {
						if (str[i] == ',') {
							links_count++; /* include the 2nd, 3rd, ... in the count */
						}
					}
				}

				if (truncated) {
					ast_str_append(buf, 0, ",%c%s", 'R', "000000");
					break;
				}
			}
		}

		if (mode == 'T') {
			continue;
		}

		/* if this node is not in transceive mode, downgrade everyone on this node if appropriate */
		str = ast_str_buffer(*buf);
		len = ast_str_strlen(*buf);
		if (flags & USE_FORMAT_RPT_ALINK) {
			/*
			 * RPT_ALINK format
			 *   L <name><mode><keyed>,<name><mode><keyed>
			 *           ^^^^^^              ^^^^^^
			 */
			for (i = len - 1; i >= spos + 2; --i) {
				/* update <mode> (<mode> is at end of token, just before <keyed>) */
				__mklinklist_mode_adjust(&str[i - 1], mode);

				/* skip back past <mode><keyed> and then to the previous ',' */
				i -= 2;
				while (i >= spos && str[i] != ',') {
					--i;
				}
			}
		} else {
			/*
			 * RPT_LINK format
			 *   L <mode><name>,<mode><name>
			 *     ^^^^^^       ^^^^^^
			 */
			for (i = spos; i < len; ++i) {
				/* update <mode> */
				__mklinklist_mode_adjust(&str[i], mode);

				/* skip past the <mode> and then to the next "," */
				while ((i < len) && (str[i] != ',')) {
					++i;
				}
			}
		}
	}
	ao2_iterator_destroy(&l_it);

	return links_count;
}

static int link_set_list_timer_cb(void *obj, void *arg, int flags)
{
	struct rpt_link *link = obj;

	if (link->name[0] == '0') {
		return 0;
	}
	/* if found matching string */
	if (link->linklisttimer > LINKLISTSHORTTIME) {
		link->linklisttimer = LINKLISTSHORTTIME + (ast_random() % 100); /* add 0 - 100 random to "de-sync" linklist messages */
	}
	return CMP_MATCH;
}

void __kickshort(struct rpt *myrpt)
{
	ao2_callback(myrpt->links, OBJ_MULTIPLE | OBJ_NODATA, link_set_list_timer_cb, NULL);
	if (myrpt->linkposttimer > LINKPOSTSHORTTIME) {
		myrpt->linkposttimer = LINKPOSTSHORTTIME;
	}
	myrpt->lastgpstime = 0;
}

void rpt_update_links(struct rpt *myrpt)
{
	struct ast_str *alink_buf, *link_buf, *obuf;
	struct ast_channel *chan;
	int nalinks, nlinks;

	alink_buf = ast_str_create(RPT_AST_STR_INIT_SIZE);
	if (!alink_buf) {
		return;
	}
	link_buf = ast_str_create(RPT_AST_STR_INIT_SIZE);
	if (!link_buf) {
		ast_free(alink_buf);
		return;
	}
	obuf = ast_str_create(RPT_AST_STR_INIT_SIZE);
	if (!obuf) {
		ast_free(alink_buf);
		ast_free(link_buf);
		return;
	}

	/* Serialize snapshots and channel var updates so concurrent link threads
	 * cannot overwrite newer RPT_ALINKS/RPT_LINKS values with stale ones. */
	ast_mutex_lock(&myrpt->update_links_lock);
	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->rxchannel) {
		rpt_mutex_unlock(&myrpt->lock);
		ast_mutex_unlock(&myrpt->update_links_lock);
		ast_free(alink_buf);
		ast_free(link_buf);
		ast_free(obuf);
		return;
	}
	nalinks = __mklinklist(myrpt, NULL, &alink_buf, USE_FORMAT_RPT_ALINK);
	nlinks = __mklinklist(myrpt, NULL, &link_buf, USE_FORMAT_RPT_LINK);
	chan = ast_channel_ref(myrpt->rxchannel);
	rpt_mutex_unlock(&myrpt->lock);
	if (!chan) {
		ast_mutex_unlock(&myrpt->update_links_lock);
		ast_free(alink_buf);
		ast_free(link_buf);
		ast_free(obuf);
		return;
	}

	if (nalinks) {
		ast_str_set(&obuf, 0, "%d,%s", nalinks, ast_str_buffer(alink_buf));
	} else {
		ast_str_set(&obuf, 0, "0");
	}
	pbx_builtin_setvar_helper(chan, "RPT_ALINKS", ast_str_buffer(obuf));
	rpt_manager_trigger(myrpt, chan, "RPT_ALINKS", ast_str_buffer(obuf));
	ast_str_set(&obuf, 0, "%d", nalinks);
	pbx_builtin_setvar_helper(chan, "RPT_NUMALINKS", ast_str_buffer(obuf));
	rpt_manager_trigger(myrpt, chan, "RPT_NUMALINKS", ast_str_buffer(obuf));

	if (nlinks) {
		ast_str_set(&obuf, 0, "%d,%s", nlinks, ast_str_buffer(link_buf));
	} else {
		ast_str_set(&obuf, 0, "0");
	}
	pbx_builtin_setvar_helper(chan, "RPT_LINKS", ast_str_buffer(obuf));
	rpt_manager_trigger(myrpt, chan, "RPT_LINKS", ast_str_buffer(obuf));
	ast_str_set(&obuf, 0, "%d", nlinks);
	pbx_builtin_setvar_helper(chan, "RPT_NUMLINKS", ast_str_buffer(obuf));
	rpt_manager_trigger(myrpt, chan, "RPT_NUMLINKS", ast_str_buffer(obuf));
	ast_mutex_unlock(&myrpt->update_links_lock);

	rpt_event_process(myrpt, chan);
	ast_channel_unref(chan);

	ast_free(alink_buf);
	ast_free(link_buf);
	ast_free(obuf);
}

int rpt_link_thread_acquire(struct rpt *myrpt)
{
	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->ready || myrpt->deleted != RPT_DELETED_NONE) {
		rpt_mutex_unlock(&myrpt->lock);
		return -1;
	}
	myrpt->active_link_threads++;
	rpt_mutex_unlock(&myrpt->lock);
	return 0;
}

void rpt_link_thread_release(struct rpt *myrpt)
{
	rpt_mutex_lock(&myrpt->lock);
	ast_assert(myrpt->active_link_threads > 0);
	if (myrpt->active_link_threads > 0) {
		myrpt->active_link_threads--;
	}
	rpt_mutex_unlock(&myrpt->lock);
}

void *rpt_link_connect(void *data)
{
	char *s1, *s2, *flag, *tele, *cp;
	char deststr[325] = "", modechange = 0;
	char sx[320];
	char **strs; /* List of pointers to links in link list string */
	struct rpt_link *l = NULL;
	struct ast_str *lstr;
	int reconnects = 0;
	int i, ns, n = 1;
	int voterlink = 0;
	struct ast_format_cap *cap;
	struct rpt_connect_data *connect_data = data;
	struct rpt *myrpt = connect_data->myrpt;
	char *node = connect_data->digitbuf;

	/*
	 * connect_data->nodedata -> s1
	 *
	 *   radio@10.0.1.244/491304,NONE
	 *     -> radio@10.0.1.244:4569/491304
	 *
	 *   radio@10.0.1.244:4573/491304,NONE
	 *     -> radio@10.0.1.244:4573/491304
	 *
	 *   radio@(10.0.1.243,[2601:5c2:200:47:a071:3bdd:5c2b:b279]):4572/491303,NONE
	 *     -> radio@(10.0.1.243,[2601:5c2:200:47:a071:3bdd:5c2b:b279]):4572/491303
	 *
	 *   echolink/el0/009999,009999
	 *     -> echolink/el0/009999
	 *
	 *   tlb/1101/66244
	 *     -> tlb/1101/66244
	 *
	 */

	if (ast_strlen_zero(node)) {
		goto cleanup;
	}

	if (!strcmp(myrpt->name, node)) { /* Do not allow connections to self */
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, REMALREADY, NULL);
		goto cleanup;
	}

	ast_debug(2, "Connect attempt to node %s, Mode = %s, Connection type: %s\n", node,
		connect_data->mode ? "Transceive" : "Monitor", connect_data->perma ? "Permalink" : "Normal");

	if (parse_node_format(connect_data->nodedata, &s1, &s2, &flag, sx, sizeof(sx))) {
		goto cleanup;
	}

	if (flag && strcmp(flag, "VOTE") == 0) {
		voterlink = 1;
		ast_debug(1, "NODE is a VOTER.\n");
	}

	rpt_mutex_lock(&myrpt->lock);
	/* try to find this one in queue */
	l = ao2_find(myrpt->links, node, 0);
	if (l) {
		/* if found */
		if ((l->mode == connect_data->mode) || (!l->chan)) {
			/* if already in this mode, just ignore */
			rpt_mutex_unlock(&myrpt->lock);
			rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
			rpt_telemetry(myrpt, REMALREADY, NULL);
			ao2_ref(l, -1);
			goto cleanup; /* Already linked */
		}
		if ((CHAN_TECH(l->chan, "echolink")) || (CHAN_TECH(l->chan, "tlb"))) {
			int was_txable = l->mode < MODE_LOCAL_MONITOR;
			int now_txable = connect_data->mode < MODE_LOCAL_MONITOR;

			ast_copy_string(myrpt->lastlinknode, node, sizeof(myrpt->lastlinknode));
			if (l->lastrx && was_txable != now_txable) {
				if (was_txable) {
					if (myrpt->remrx_links_txable) {
						myrpt->remrx_links_txable--;
					}
				} else {
					myrpt->remrx_links_txable++;
				}
			}
			l->mode = connect_data->mode;
			rpt_mutex_unlock(&myrpt->lock);
			ao2_ref(l, -1);
			goto cleanup;
		}
		rpt_mutex_unlock(&myrpt->lock);
		reconnects = l->reconnects;
		/* Demote before hangup so permalinks cannot redial during mode change. */
		rpt_link_stop_retries_silent(l);
		l->killme = 1; /* replace in place: no discpgm; new link follows */
		modechange = 1;
		ao2_ref(l, -1);
	} else { /* Check to see if this node is already linked */
		lstr = ast_str_create(RPT_AST_STR_INIT_SIZE);
		if (!lstr) {
			rpt_mutex_unlock(&myrpt->lock);
			goto cleanup;
		}
		n = __mklinklist(myrpt, NULL, &lstr, USE_FORMAT_RPT_LINK) + 1;
		rpt_mutex_unlock(&myrpt->lock);
		strs = ast_malloc(n * sizeof(char *));
		if (!strs) {
			ast_free(lstr);
			goto cleanup;
		}
		ns = finddelim(ast_str_buffer(lstr), strs, n);
		for (i = 0; i < ns; i++) {
			if ((*strs[i] < '0') || (*strs[i] > '9')) {
				strs[i]++;
			}
			if (!strcmp(strs[i], node)) {
				ast_free(lstr);
				ast_free(strs);
				rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
				rpt_telemetry(myrpt, REMALREADY, NULL);
				goto cleanup; /* Already linked */
			}
		}
		ast_free(strs);
		ast_free(lstr);
	}
	ast_copy_string(myrpt->lastlinknode, node, sizeof(myrpt->lastlinknode));
	/* establish call */
	l = ao2_alloc(sizeof(struct rpt_link), rpt_link_destroy);
	if (!l) {
		goto cleanup;
	}
	l->linklist = ast_str_create(RPT_AST_STR_INIT_SIZE);
	if (!l->linklist) {
		ao2_ref(l, -1);
		goto cleanup;
	}
	l->mode = connect_data->mode;
	l->outbound = 1;
	l->thisconnected = 0;
	voxinit_link(l, 1);
	ast_copy_string(l->name, node, sizeof(l->name));
	l->isremote = (flag && ast_true(flag));
	if (modechange) {
		l->connected = 1;
	}
	l->hasconnected = l->perma = connect_data->perma;
	l->newkeytimer = NEWKEYTIME;
	l->link_newkey = RADIO_KEY_NOT_ALLOWED;
	l->voterlink = voterlink;
	if (strncasecmp(s1, "echolink/", 9) == 0) {
		l->link_newkey = RADIO_KEY_ALLOWED;
	}
	if (!strncasecmp(s1, "iax2/", 5) || !strncasecmp(s1, "echolink/", 9) || !strncasecmp(s1, "tlb/", 4)
#ifdef ALLOW_LOCAL_CHANNELS
		|| !strncasecmp(s1, "local/", 6)
#endif
	) {
		ast_copy_string(deststr, s1, sizeof(deststr));
	} else {
		snprintf(deststr, sizeof(deststr), "IAX2/%s", s1);
	}
	tele = strchr(deststr, '/');
	if (!tele) {
		ast_log(LOG_WARNING, "link3:Dial number (%s) must be in format tech/number\n", deststr);
		ao2_ref(l, -1);
		goto cleanup;
	}
	*tele++ = 0;

	cap = ast_format_cap_alloc(AST_FORMAT_CAP_FLAG_DEFAULT);
	if (!cap) {
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, CONNFAIL, NULL);
		ao2_ref(l, -1);
		goto cleanup;
	}

	ast_format_cap_append(cap, ast_format_slin, 0);

	if (!strncasecmp(deststr, "echolink", 8)) {
		char tel1[100];

		ast_copy_string(tel1, tele, sizeof(tel1));
		cp = strchr(tel1, '/');
		if (cp) {
			cp++;
		} else {
			cp = tel1;
		}
		ast_copy_string(cp, node + 1, sizeof(tel1) - (cp - tel1));
		l->chan = ast_request(deststr, cap, NULL, NULL, tel1, NULL);
	} else {
		l->chan = ast_request(deststr, cap, NULL, NULL, tele, NULL);
	}
	if (!l->chan) {
		ast_log(LOG_WARNING, "Unable to place call to %s/%s\n", deststr, tele);
		donodelog_fmt(connect_data->myrpt, "LINKFAIL,%s/%s", deststr, tele);
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, CONNFAIL, NULL);
		ao2_ref(l, -1);
		ao2_ref(cap, -1);
		goto cleanup;
	}

	if (rpt_make_call(l->chan, tele, 2000, deststr, "Remote Rx", "remote", myrpt->name, l->name)) {
		donodelog_fmt(connect_data->myrpt, "LINKFAIL,%s/%s", deststr, tele);
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, CONNFAIL, NULL);
		ast_hangup(l->chan);
		ao2_ref(l, -1);
		ao2_ref(cap, -1);
		goto cleanup;
	}

	if (__rpt_request_local(l, cap, RPT_PCHAN, RPT_LINK_CHAN, "IAXLink")) {
		ao2_ref(cap, -1);
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, CONNFAIL, NULL);
		ast_hangup(l->chan);
		ao2_ref(l, -1);
		goto cleanup;
	}

	ao2_ref(cap, -1);

	if (rpt_conf_add(l->pchan, myrpt, RPT_CONF)) {
		rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
		rpt_telemetry(myrpt, CONNFAIL, NULL);
		ast_hangup(l->chan);
		ast_hangup(l->pchan);
		ao2_ref(l, -1);
		goto cleanup;
	}
	ast_mutex_init(&l->altaudio_lock);
	/* Only create and attach the factory if a link can actually use it. */
	if (link_may_altlink(l)) {
		ast_slinfactory_init_with_format(&l->altaudio, ast_format_slin);
		l->altaudio_enabled = 1;
	}

	rpt_mutex_lock(&myrpt->lock);
	if (!myrpt->ready || myrpt->deleted != RPT_DELETED_NONE) {
		rpt_mutex_unlock(&myrpt->lock);
		if (l->altaudio_enabled) {
			ast_mutex_lock(&l->altaudio_lock);
			ast_slinfactory_destroy(&l->altaudio);
			ast_mutex_unlock(&l->altaudio_lock);
			l->altaudio_enabled = 0;
		}
		ast_mutex_destroy(&l->altaudio_lock);
		ast_hangup(l->chan);
		ast_hangup(l->pchan);
		ao2_ref(l, -1);
		goto cleanup;
	}
	if (tlb_query_node_exists(node)) {
		init_linkmode(myrpt, l, LINKMODE_TLB);
	} else if (IS_ECHOLINK_NODE(node)) {
		init_linkmode(myrpt, l, LINKMODE_ECHOLINK);
	} else {
		l->linkmode = 0;
	}
	l->reconnects = reconnects;
	/* insert at end of queue */
	l->max_retries = MAX_RETRIES;
	if (connect_data->perma) {
		l->max_retries = MAX_RETRIES_PERM;
	}
	if (l->isremote) {
		l->retries = l->max_retries + 1;
	}
	l->rxlingertimer = RX_LINGER_TIME;
	rpt_link_add(myrpt->links, l);
	__kickshort(myrpt);
	rpt_mutex_unlock(&myrpt->lock);
	myrpt->linkactivityflag = 1;
	rpt_telem_select(myrpt, connect_data->command_source, connect_data->mylink);
	rpt_telemetry(myrpt, COMPLETE, NULL);

	/* Service the link channel */
	process_link_channel(myrpt, l);
	/* call has ended, clean up */
	ao2_ref(l, -1);

cleanup:
	ast_free(connect_data->digitbuf);
	ast_free(connect_data);
	rpt_link_thread_release(myrpt);
	return NULL;
}
